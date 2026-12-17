"""Exercise the seed and setup entry points with synthetic Git and GitHub responses."""
import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

import setup
import seed_job as seed
import ship_records
import test_record_resolver as fixture


class StagingProductHistoryTests(unittest.TestCase):
    setUpClass = fixture.ResolverTests.__dict__["setUpClass"]
    add = fixture.ResolverTests.add

    def setUp(self):
        fixture.ResolverTests.setUp(self)
        self.runner = mock.Mock(spec=setup.Runner)
        self.runner.root = self.repo
        self.runner.git.side_effect = lambda *args: self.world.main if args[0] == "rev-parse" else ""
        self.runner.run.side_effect = self.local_gh
        self.enterContext(mock.patch.object(shutil, "which", side_effect={"gh": str(self.gh), "git": str(self.git)}.get))
        self.enterContext(mock.patch.object(ship_records.runtime, "bounded_command", self.world))
        self.target = {}
        self.support_images = {"source_sha": self.world.main}
        for name in ("graph-stub", "bootstrap"):
            repository = "ghcr.io/medtechcorps-netizen/rereply-staging-" + name
            digest = "sha256:" + "a" * 64
            self.support_images[name] = repository + "@" + digest
            self.target[name.replace("-", "_")] = {"source_sha": self.world.main, "image": self.support_images[name]}
            self.world.fake.image_attestations[repository, digest] = [{
                "workflow": ".github/workflows/staging-images.yml", "signer": self.world.main,
                "source": self.world.main, "predicate_type": seed.release_record.SLSA_PREDICATE, "predicate": {},
            }]

    def local_gh(self, argv):
        if argv[1:] == ["api", "--hostname", "github.com", "repos/" + setup.REPOSITORY + "/commits/main"]:
            return json.dumps({"sha": self.world.main}).encode()
        if argv[1:] == ["auth", "token", "--hostname", "github.com"]:
            return fixture.support.GH_TOKEN.encode() + b"\n"
        command = self.world.fake(list(argv))
        if command.returncode:
            raise setup.Refused("command-failed-or-ambiguous")
        return command.stdout

    def seed_release(self, document):
        raw = self.world.fake.assets[document["release"]]
        self.enterContext(mock.patch.multiple(seed, RELEASE=document["release"], SOURCE=document["sha"],
            MANIFEST=fixture.common.sha256_bytes(raw), WEB=document["images"]["web"]))

    def expected_staging_commands(self, commands):
        # Replace exactly seven adjacent single-tree, size and contents triples.
        # Preserve every blob read, its OID and the boundaries of the other work.
        paths = fixture.policy.SOURCE_PATHS
        output = []
        index = groups = 0
        while index < len(commands):
            cmd = commands[index]
            if not (cmd[-5:-3] == ["ls-tree", "-z"] and cmd[-2:] == ["--", paths[0]]):
                output.append(cmd)
                index += 1
                continue
            prefix, sha = cmd[:-5], cmd[-3]
            self.assertEqual(prefix[0], str(self.git))
            self.assertEqual(prefix[-1], "advice.graftFileDeprecated=false")
            output.append(prefix + ["ls-tree", "-l", "-z", "--full-tree", sha, "--", *paths])
            for path in paths:
                entry, size, contents = commands[index:index + 3]
                self.assertEqual(entry, prefix + ["ls-tree", "-z", sha, "--", path])
                self.assertEqual(size, prefix + ["cat-file", "-s", contents[-1]])
                self.assertEqual(contents, prefix + ["cat-file", "blob", contents[-1]])
                output.append(contents)
                index += 3
            groups += 1
        self.assertGreater(groups, 0)
        self.assertEqual(len(commands) - len(output), groups * 13)
        return output

    def test_staging_combined_metadata_rejects_invalid_entries(self):
        git = fixture.resolver.source_git
        paths = fixture.policy.SOURCE_PATHS
        rev = "1" * 40
        oid = "a" * 40
        good = [f"100644 blob {oid}       1\t{path}\0".encode() for path in paths]
        other = good[1:]
        for label, entries in (
            ("missing", other),
            ("missing terminator", good[:-1] + [good[-1][:-1]]),
            ("duplicate", [good[1], *other]),
            ("unexpected", [good[0].replace(b"internal/", b"other/"), *other]),
            ("reordered", [good[1], good[0], *good[2:]]),
            ("trailing", [*good, b"\0"]),
            ("symlink", [good[0].replace(b"100644", b"120000"), *other]),
            ("tree", [good[0].replace(b"blob", b"tree"), *other]),
            ("object", [good[0].replace(oid.encode(), b"a" * 39 + b"g"), *other]),
            ("unknown", [good[0].replace(b"1\t", b"-\t"), *other]),
            ("zero", [good[0].replace(b"1\t", b"0\t"), *other]),
            ("large", [good[0].replace(b"1\t", b"4194305\t"), *other]),
            ("sum", [item.replace(b"1\t", b"2000000\t") for item in good]),
        ):
            with self.subTest(case=label):
                reader = git.ImmutableGit(self.repo, self.git, capture=self.world)
                seen = []
                original = self.world.git
                def capture(args):
                    if args[:2] == ["cat-file", "-t"]:
                        seen.append(args)
                        return fixture.rt.runtime.Capture(0, b"commit\n", b"")
                    if args[0] == "ls-tree":
                        seen.append(args)
                        self.assertEqual(args, ["ls-tree", "-l", "-z", "--full-tree", rev, "--", *paths])
                        return fixture.rt.runtime.Capture(0, b"".join(entries), b"")
                    return original(args)
                with mock.patch.object(self.world, "git", side_effect=capture):
                    with self.assertRaises(git.SourceGitRefusal):
                        with reader.operation():
                            reader.reviewed_staging_v0(rev)
                self.assertTrue(reader.failed)
                self.assertEqual(len(seen), 2)

    def test_staging_combined_metadata_returns_same_facts_and_checks_sizes(self):
        git = fixture.resolver.source_git
        rev = self.add()["sha"]
        source = git.ImmutableGit(self.repo, self.git, capture=self.world)
        with source.operation():
            before = source.calls
            original = source.reviewed_v0(rev)
            split = source.calls
            combined = source.reviewed_staging_v0(rev)
            self.assertEqual((split - before, source.calls - split), (22, 9))
            self.assertEqual(combined, original)
        original_git = self.world.git
        for fault in ("truncated", "same-length replacement"):
            with self.subTest(fault=fault):
                def capture(args):
                    result = original_git(args)
                    if args[:2] != ["cat-file", "blob"]:
                        return result
                    data = result.stdout
                    changed = data[:-1] if fault == "truncated" else b"\0" + data[1:]
                    return fixture.rt.runtime.Capture(0, changed, b"")
                reader = git.ImmutableGit(self.repo, self.git, capture=self.world)
                with mock.patch.object(self.world, "git", side_effect=capture):
                    with self.assertRaises(git.SourceGitRefusal):
                        with reader.operation():
                            reader.reviewed_staging_v0(rev)
                self.assertTrue(reader.failed)

    def test_staging_preserves_full_history_trace_and_caps_immutable_git(self):
        old = self.add(version=1)
        latest = self.add()

        def commands():
            # Manifest paths differ only by the temporary directory assigned to each reader.
            return [[str(Path(*Path(arg).parts[-3:])) if Path(arg).name == 'release-manifest.json' else arg
                     for arg in argv] for argv, _ in self.world.trace]

        # Three seconds remain for the final commands, including the 2.25-second cleanup reserve.
        git = fixture.resolver.source_git
        for tag, expected, elapsed in ((None, latest, 0), (None, latest, 1497), (old['release'], old, 1497)):
            with self.subTest(tag=tag, elapsed=elapsed), mock.patch.object(ship_records.time, "monotonic", self.clock):
                self.world.trace.clear()
                self.world.after = None
                start = self.clock.now
                normal = ship_records.read(self.repo, gh_binary=self.gh, git_binary=self.git, token=fixture.support.GH_TOKEN,
                    scratch_dir=self.root / f"reference-{start}-{elapsed}", selected_tag=tag, deadline=start + 600)
                reference = self.expected_staging_commands(commands())
                self.assertEqual(normal.selected.release, expected["release"])
                self.assertTrue(any("attestation" in argv for argv in reference))
                self.world.trace.clear()

                def advance(argv):
                    if "attestation" in argv:
                        self.clock.now = start + elapsed
                self.world.after = advance
                with mock.patch.object(git, "ImmutableGit", wraps=git.ImmutableGit) as opened:
                    result = setup.signed_product(self.runner, self.world.main, tag=tag)
                self.assertEqual(result.document, expected)
                # Normalize only the two listed tag GETs inside each snapshot.
                # Keep selected/latest rereads and both snapshot boundaries exact.
                actual = commands()
                def tag_pages(trace):
                    return [i for i, argv in enumerate(trace)
                            if argv[1:4] == ["api", "--method", "GET"]
                            and argv[4] == ship_records.transport.API + "/tags?per_page=100&page=1"]
                pages = tag_pages(reference)
                self.assertEqual(len(pages), 2)
                self.assertEqual(tag_pages(actual), pages)
                for offset in pages:
                    block = slice(offset + 1, offset + 3)
                    self.assertEqual([argv[1:4] for argv in reference[block]],
                                     [["api", "--method", "GET"]] * 2)
                    self.assertCountEqual([argv[4] for argv in reference[block]],
                                          [ship_records.transport.API + "/git/ref/tags/" + row["release"]
                                           for row in (old, latest)])
                    self.assertCountEqual(actual[block], reference[block])
                    actual[block] = reference[block]
                def image_positions(trace):
                    return [i for i, argv in enumerate(trace)
                            if argv[1:3] == ['attestation', 'verify'] and argv[3].startswith('oci://')]
                positions = image_positions(reference)
                self.assertEqual(image_positions(actual), positions)
                self.assertEqual(len(positions), 12)  # six legacy and two releases of three images
                first, end = positions[6], positions[-1] + 1
                self.assertEqual(positions[6:], list(range(first, end)))
                self.assertEqual(actual[:first], reference[:first])
                self.assertEqual(actual[end:], reference[end:])
                self.assertCountEqual(actual[first:end], reference[first:end])
                for doc in (old, latest):
                    def for_record(trace):
                        return [argv for argv in trace[first:end]
                                if argv[argv.index('--source-digest') + 1] == doc['sha']]
                    self.assertEqual(len(for_record(reference)), 3)
                    self.assertEqual(for_record(actual), for_record(reference))
                opened.assert_called_once()
                self.assertEqual(opened.call_args.kwargs.get("profile", "default"), "default")
                self.assertEqual(opened.call_args.kwargs["limits"], git.Limits(seconds=min(1500 - elapsed, 600)))

    def test_new_window_accepts_its_verified_v2_release(self):
        original = self.add()
        self.seed_release(original)
        self.assertEqual(seed.verify_subject(self.runner, self.target), original["images"])

    def test_recovery_selects_the_original_v2_release_after_main_advances(self):
        original = self.add()
        self.add()
        self.seed_release(original)
        self.assertEqual(seed.verify_subject(self.runner, self.target, existing_installation=True), original["images"])
        with self.assertRaisesRegex(setup.Refused, "signed-release-changed"):
            seed.verify_subject(self.runner, self.target)

    def test_new_window_refuses_a_concurrent_main_fetch_during_verification(self):
        original = self.add()
        self.seed_release(original)
        original_tip = self.world.main
        def git(*args):
            if args == ("rev-parse", "HEAD"):
                return original_tip
            if args == ("rev-parse", "origin/main"):
                return self.world.main
            return ""
        self.runner.git.side_effect = git
        local_gh = self.local_gh
        def advance(argv):
            if argv[1:3] == ["auth", "token"]:
                self.world.main = "f" * 40
            return local_gh(argv)
        self.runner.run.side_effect = advance
        with self.assertRaisesRegex(setup.Refused, "stale-main-reference"):
            seed.verify_subject(self.runner, self.target)
        self.assertEqual(seed.verify_subject(self.runner, self.target, existing_installation=True),
                         original["images"])

    def test_setup_honours_existing_product_in_mixed_signed_history(self):
        first = self.add(version=1)
        latest = self.add()
        kit = setup.Setup.__new__(setup.Setup)
        kit.runner, kit.images = self.runner, self.support_images
        kit.state = {"product": {"sha": first["sha"], "images": first["images"]}}
        with mock.patch.object(setup.schema_change, "check", return_value=[]):
            saved = kit.verify_images()
            self.assertEqual(saved.sha, first["sha"])
            self.assertEqual(saved.images, first["images"])
            self.assertIs(saved._asdict()["db_change"], False)
            kit.state = None
            current = kit.verify_images()
        self.assertEqual(current._asdict()["document"], latest)
        self.assertEqual(current._asdict()["db_change"], "none")

    def test_seed_refuses_different_product_or_support_attestations(self):
        original = self.add()
        self.seed_release(original)
        product = (fixture.common.IMAGE_REPOSITORY["web"], original["images"]["web"])
        support = self.support_images["graph-stub"].split("@")
        for key, error in ((product, fixture.common.ReleaseError), (tuple(support), setup.Refused)):
            with self.subTest(subject=key[0]), mock.patch.dict(self.world.fake.image_attestations, {key: []}):
                with self.assertRaises(error):
                    seed.verify_subject(self.runner, self.target)

    def test_existing_setup_refuses_an_absent_or_changed_product(self):
        original = self.add()
        kit = setup.Setup.__new__(setup.Setup)
        kit.runner, kit.images = self.runner, self.support_images
        for stored in ({}, None, {"sha": original["sha"], "images": {}}):
            kit.state = {"product": stored}
            with self.subTest(stored=stored), self.assertRaisesRegex(setup.Refused, "private-product-record-not-verified"):
                kit.verify_images()
