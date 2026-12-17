"""Fake read-only GH and disposable Git; no live GitHub or workspace Git."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import record_transport as rt
import release_record as records
import ship_common as common
import source_git
import test_ship_release_record_v2 as wire
import test_ship_support as support


class Clock:
    def __init__(self): self.now = 100.0
    def __call__(self): return self.now


class World:
    def __init__(self):
        self.fake = support.FakeGh()
        self.main = "a" * 40
        self.calls = []
        self.overrides = {}
        self.after_verify = None
        self.nonzero = False

    def add(self, document, **kwargs):
        return self.fake.add_record(document, **kwargs)

    def __call__(self, argv, **options):
        self.calls.append((list(argv), dict(options)))
        if self.nonzero:
            return rt.runtime.Capture(1, b"private stdout", b"private stderr")
        args = argv[1:]
        if args == ["--version"] or args[:2] == ["attestation", "verify"]:
            result = self.fake(argv, env=options["env"])
            if args[:2] == ["attestation", "verify"] and self.after_verify:
                self.after_verify(args[2])
            return rt.runtime.Capture(result.returncode, result.stdout, result.stderr)
        if args[:3] != ["api", "--method", "GET"]:
            raise AssertionError("unexpected fake command")
        path = args[3]
        if path in self.overrides:
            value = self.overrides[path]
            return rt.runtime.Capture(0, value if type(value) is bytes else common.canonical_file_bytes(value), b"")
        if path == rt.API:
            value = {"id": rt.REPOSITORY_ID, "full_name": common.REPOSITORY}
        elif path == rt.API + "/git/ref/heads/main":
            value = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.main}}
        elif path.startswith(rt.API + "/releases?per_page=100&page="):
            page = int(path.rsplit("=", 1)[1])
            value = self.fake.releases[(page-1)*100:page*100]
        elif path.startswith(rt.API + "/tags?per_page=100&page="):
            page = int(path.rsplit("=", 1)[1])
            rows = [{"name": row["ref"].removeprefix("refs/tags/"), "commit": {"sha": row["object"]["sha"]}}
                    for row in self.fake.tags]
            value = rows[(page-1)*100:page*100]
        elif path.startswith(rt.API + "/git/ref/tags/"):
            name = path.removeprefix(rt.API + "/git/ref/tags/")
            value = next(row for row in self.fake.tags if row["ref"] == "refs/tags/" + name)
        elif path.startswith(rt.API + "/releases/tags/"):
            name = path.removeprefix(rt.API + "/releases/tags/")
            value = next(row for row in self.fake.releases if row["tag_name"] == name)
        elif path.startswith(rt.API + "/releases/assets/"):
            identity = int(path.rsplit("/", 1)[1])
            name = next(row["tag_name"] for row in self.fake.releases if row["assets"][0]["id"] == identity)
            return rt.runtime.Capture(0, self.fake.assets[name], b"")
        else:
            raise AssertionError("unexpected fake route")
        return rt.runtime.Capture(0, common.canonical_file_bytes(value), b"")


class ReleaseTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.binary = self.root / "gh.exe"
        self.binary.write_bytes(b"fake executable never launched")
        self.world = World()
        self.clock = Clock()
        self.serial = 0

    def client(self, *, world=None, deadline=700, profile="default"):
        self.serial += 1
        base = self.root / str(self.serial)
        base.mkdir()
        config, work = base / "config", base / "work"
        config.mkdir(); work.mkdir()
        world = world or self.world
        budget = rt.OperationBudget(deadline, capture=world, clock=self.clock, profile=profile)
        return rt.ReleaseGh(self.binary, support.GH_TOKEN, config, work, budget=budget,
                            base_env={"PATH": "/usr/bin", "SHIP_DO_TOKEN": "private"})

    def first(self):
        return support.manifest(kind="promote", sha="2"*40, images=support.NEW,
            previous="prod-0000", deployed_at="2026-10-04T12:00:00Z")

    def collect(self, client):
        return list(records.collect_authenticated_records(client, work_dir=client.work_dir))

    def test_fixed_contract_queries_typed_variables_and_same_capture_budget(self):
        client = self.client(); client.capture_snapshot()
        calls, original = [], self.world
        def capture(argv, **options):
            if argv[1:5] == ["api", "--method", "POST", "graphql"]:
                calls.append((list(argv), options))
                return rt.runtime.Capture(0, b'{"data":{}}', b"")
            return original(argv, **options)
        client.budget._capture = capture
        before = client.budget.commands
        for stage, kwargs in (("associations", {}), ("labels", {"number": 268}),
                              ("events", {"number": 268, "after": "opaque-end-cursor"})):
            self.assertEqual(client._contract_page(stage, self.world.main,
                byte_allowance=rt._CONTRACT_BYTES, **kwargs), b'{"data":{}}')
            self.assertIsNone(client._contract_request)
        self.assertEqual(client.budget.commands, before + 3)
        for (args, options), stage in zip(calls, ("associations", "labels", "events")):
            self.assertIn("query=" + rt._CONTRACT_QUERIES[stage], args)
            self.assertIn("candidate=" + self.world.main, args)
            self.assertIn("owner=medtechcorps-netizen", args)
            self.assertIn("name=whatomate", args)
            self.assertNotIn(support.GH_TOKEN, args)
            self.assertNotIn("SHIP_DO_TOKEN", options["env"])
            self.assertEqual(options["env"]["GH_HOST"], "github.com")
            self.assertLessEqual(options["stdout_limit"] + options["stderr_limit"], rt._CONTRACT_BYTES)
        number = calls[1][0].index("number=268")
        self.assertEqual(calls[1][0][number - 1], "-F")
        self.assertNotIn("after=opaque-end-cursor", calls[1][0])
        self.assertIn("after=opaque-end-cursor", calls[2][0])

    def test_contract_method_refuses_arbitrary_source_stage_and_variables(self):
        cases = [("mutation", self.world.main, {}), ("associations", "main", {}),
                 ("associations", "b" * 40, {}), ("associations", self.world.main, {"number": 268}),
                 ("labels", self.world.main, {"number": True}),
                 ("labels", self.world.main, {"number": 2**31}),
                 ("labels", self.world.main, {"number": 268, "after": "cursor"}),
                 ("events", self.world.main, {"number": 268, "after": "PRIVATE\n"})]
        for stage, sha, kwargs in cases:
            with self.subTest(stage=stage, kwargs=kwargs):
                client = self.client(); client.capture_snapshot(); before = len(self.world.calls)
                with self.assertRaises(rt.TransportRefusal) as caught:
                    client._contract_page(stage, sha, byte_allowance=rt._CONTRACT_BYTES, **kwargs)
                self.assertNotIn("PRIVATE", str(caught.exception))
                self.assertTrue(client.budget.failed)
                self.assertEqual(len(self.world.calls), before)
        client = self.client(); client.capture_snapshot(); before = len(self.world.calls)
        with self.assertRaises(rt.TransportRefusal):
            client._run(["api", "--method", "POST", "graphql", "-f", "query=mutation { PRIVATE }"], code="ignored")
        self.assertEqual(len(self.world.calls), before)

    def test_contract_reserves_stderr_and_restores_scope_on_failure(self):
        for mode in ("bounded", "stderr", "nonzero"):
            client = self.client(); client.capture_snapshot(); options_seen = []
            def capture(argv, **options):
                options_seen.append(options)
                return rt.runtime.Capture(1 if mode == "nonzero" else 0, b"{}",
                                          b"PRIVATE" if mode == "stderr" else b"")
            client.budget._capture = capture
            call = lambda: client._contract_page("associations", self.world.main,
                                                 byte_allowance=rt._CONTRACT_STDERR + 12)
            if mode == "bounded": self.assertEqual(call(), b"{}")
            else:
                with self.assertRaises(rt.TransportRefusal) as caught: call()
                self.assertNotIn("PRIVATE", str(caught.exception))
                self.assertTrue(client.budget.failed)
            self.assertIsNone(client._contract_request)
            self.assertEqual(options_seen[0]["stdout_limit"], 12)
            self.assertEqual(options_seen[0]["stderr_limit"], rt._CONTRACT_STDERR)

    def test_contract_foreign_scope_replacement_is_preserved_and_poisoned(self):
        client = self.client(); client.capture_snapshot(); foreign = object()
        def capture(argv, **options):
            client._contract_request = foreign
            return rt.runtime.Capture(0, b"{}", b"")
        client.budget._capture = capture
        with self.assertRaises(rt.TransportRefusal):
            client._contract_page("associations", self.world.main, byte_allowance=rt._CONTRACT_BYTES)
        self.assertIs(client._contract_request, foreign)
        self.assertTrue(client.budget.failed)

    def test_mixed_raw_and_final_snapshot_with_real_inherited_verifier(self):
        first, second = self.first(), wire.v2()
        raw1, raw2 = self.world.add(first), self.world.add(second)
        self.world.fake.attest_ship_images(first["images"], first["sha"])
        self.world.fake.attest_ship_images(second["images"], second["sha"])
        client = self.client()
        snapshot = client.capture_snapshot()
        items = self.collect(client)
        self.assertEqual([item.raw for item in items], [raw1, raw2])
        for item in items:
            verified = client.verify_selected_images(item)
            self.assertEqual(verified.record_sha, item.sha)
            self.assertEqual(set(dict(verified.source_shas).values()), {item.sha})
        self.assertIs(client.recheck(snapshot, selected_tag=first["release"], latest_tag=second["release"]), snapshot)
        self.assertFalse(client.budget.closed)
        client.budget.close()
        with self.assertRaises(rt.TransportRefusal): client.releases()
        for args, options in self.world.calls:
            self.assertNotIn("--paginate", args)
            self.assertNotIn("SHIP_DO_TOKEN", options["env"])
            self.assertEqual(options["env"]["GH_HOST"], "github.com")

    def staging_pair(self):
        for doc in (self.first(), wire.v2()):
            self.world.add(doc)
            self.world.fake.attest_ship_images(doc['images'], doc['sha'])
        client = self.client(profile="staging-history")
        client.capture_snapshot()
        return client, self.collect(client)

    def test_staging_tag_workers_isolate_homes_charge_bytes_and_repeat_both_snapshots(self):
        previous = "prod-0000"
        for i in range(1, 10):
            doc = support.manifest(kind="promote", sha=str(i) * 40, images=support.NEW,
                                   previous=previous, deployed_at=f"2026-10-04T12:00:0{i}Z")
            self.world.add(doc)
            previous = doc["release"]
        client = self.client(profile="staging-history")
        budget = client.budget
        before = budget.commands, budget.captured_bytes
        gate = threading.Barrier(4, timeout=5)
        lock = threading.Lock()
        homes, sizes, final = {}, [], []
        main_home = str(client._config)

        def capture(argv, **options):
            if argv[4].startswith(rt.API + "/git/ref/tags/"):
                self.assertEqual(argv[1:4], ["api", "--method", "GET"])
                env = options["env"]
                path = env["GH_CONFIG_DIR"]
                if path == main_home:
                    final.append(argv[4])
                else:
                    self.assertTrue(all(env[k] == path for k in ("HOME", "USERPROFILE", "XDG_CACHE_HOME", "LOCALAPPDATA")))
                    self.assertNotIn("SHIP_DO_TOKEN", env)
                    with lock:
                        first = path not in homes
                        homes.setdefault(path, []).append(argv[4])
                    if first:
                        gate.wait()
            result = self.world(argv, **options)
            with lock:
                sizes.append(len(result.stdout) + len(result.stderr))
            return result

        budget._capture = capture
        start = client.capture_snapshot()
        paths = [rt.API + "/git/ref/tags/" + row.release for row in start.records]
        self.assertEqual(len(paths), 9)
        self.assertCountEqual([tag for part in homes.values() for tag in part], paths)
        self.assertEqual(len(homes), 4)
        self.assertFalse(final)
        first = set(homes)
        self.assertIs(client.recheck(start, selected_tag=start.records[0].release,
                                     latest_tag=start.records[-1].release), start)
        self.assertCountEqual([tag for key in homes.keys() - first for tag in homes[key]], paths)
        self.assertEqual(len(homes), 8)
        self.assertEqual(final, [paths[0], paths[-1]])
        self.assertTrue(all(not Path(path).exists() for path in homes))
        self.assertEqual((budget.commands, budget.captured_bytes), (before[0] + len(sizes), before[1] + sum(sizes)))

    def test_staging_rechecks_paged_tag_targets_and_the_final_selection(self):
        doc = self.first()
        self.world.add(doc)
        tag = doc["release"]
        path = rt.API + "/git/ref/tags/" + tag
        changed = {"ref": "refs/tags/" + tag, "object": {"type": "commit", "sha": "f" * 40}}
        for when in (1, 2, 3):
            with self.subTest(when=when):
                client = self.client(profile="staging-history")
                calls = []

                def capture(argv, **options):
                    if argv[4] == path:
                        calls.append(options["env"]["GH_CONFIG_DIR"])
                        if len(calls) == when:
                            return rt.runtime.Capture(0, common.canonical_file_bytes(changed), b"")
                    return self.world(argv, **options)

                client.budget._capture = capture
                with self.assertRaises(rt.TransportRefusal):
                    initial = client.capture_snapshot()
                    client.recheck(initial, selected_tag=tag, latest_tag=tag)
                self.assertTrue(client.budget.failed)
                self.assertEqual(len(calls), when)
                self.assertTrue(all(not Path(p).exists() for p in calls[:2]))
                if when == 3:
                    self.assertEqual(calls[-1], str(client._config))

    def test_staging_tag_error_stops_the_snapshot_and_joins_peers(self):
        docs = self.first(), wire.v2()
        for doc in docs:
            self.world.add(doc)
        client = self.client(profile="staging-history")
        entered = threading.Barrier(2, timeout=5)
        exited = threading.Event()
        homes = []

        def capture(argv, **options):
            if not argv[4].startswith(rt.API + "/git/ref/tags/"):
                return self.world(argv, **options)
            homes.append(options["env"]["GH_CONFIG_DIR"])
            entered.wait()
            if argv[4].endswith("/" + docs[0]["release"]):
                return rt.runtime.Capture(1, b"", b"failed")
            try:
                return self.world(argv, **options)
            finally:
                exited.set()

        client.budget._capture = capture
        with self.assertRaises(rt.TransportRefusal):
            client.capture_snapshot()
        self.assertIsNone(client._snapshot)
        self.assertTrue(client.budget.failed)
        self.assertTrue(exited.is_set())
        self.assertTrue(all(not Path(p).exists() for p in homes))
        self.assertFalse(client.budget._lock.locked())

    def test_staging_tag_workers_never_receive_a_fresh_budget(self):
        self.world.add(self.first())
        for fault in ("commands", "bytes", "deadline"):
            with self.subTest(fault=fault):
                client = self.client(profile="staging-history")
                budget = client.budget
                exact = []
                self.clock.now = 100

                def capture(argv, **options):
                    if argv[4].startswith(rt.API + "/git/ref/tags/"):
                        exact.append(argv[4])
                        self.assertEqual(fault, "deadline")
                        self.assertLessEqual(options["timeout"], 0.75)
                        self.clock.now = 700
                    result = self.world(argv, **options)
                    if argv[4].startswith(rt.API + "/tags?"):
                        if fault == "commands":
                            budget.commands = rt.MAX_COMMANDS
                        elif fault == "bytes":
                            budget.captured_bytes = rt.MAX_BYTES - len(result.stdout) - len(result.stderr) - 65536
                        else:
                            self.clock.now = 697
                    return result

                budget._capture = capture
                with self.assertRaises(rt.TransportRefusal):
                    client.capture_snapshot()
                self.assertTrue(budget.failed)
                self.assertIsNone(client._snapshot)
                self.assertEqual(len(exact), int(fault == "deadline"))
                self.assertEqual(budget._failure_category, "deadline" if fault == "deadline" else "bound")

    def test_staging_tag_scope_rejects_unlisted_or_repeated_commands(self):
        doc = self.first()
        self.world.add(doc)
        tag = doc["release"]
        self.assertNotEqual(tag, wire.v2()["release"])
        path = rt.API + "/git/ref/tags/" + tag
        for fault in ("repeated", "unexpected", "verb", "image", "binary", "profile", "limit"):
            with self.subTest(fault=fault):
                client = self.client(profile="default" if fault == "profile" else "staging-history")
                budget = client.budget
                original = budget.commands
                args = [client.gh_bin, "api", "--method", "GET", path, *rt.HEADERS]
                options = dict(env=client._env, timeout=30, stdout_limit=4 * rt.MIB, stderr_limit=65536)
                with self.assertRaises(rt.TransportRefusal):
                    batch = rt._StagingTagBatch(budget, client.gh_bin, [(tag, doc["sha"])])
                    if fault == "repeated":
                        batch.capture(args, **options)
                    elif fault == "unexpected":
                        args[4] = rt.API + "/git/ref/tags/" + wire.v2()["release"]
                    elif fault == "verb":
                        args[3] = "POST"
                    elif fault == "binary":
                        args[0] = "different"
                    elif fault == "image":
                        args[1:] = ["attestation", "verify", "oci://image"]
                    elif fault == "limit":
                        options["timeout"] = 60
                    batch.capture(args, **options)
                self.assertEqual(budget.commands, original + int(fault == "repeated"))
                self.assertTrue(budget.failed)

    def test_staging_image_reads_overlap_with_isolated_homes_and_ordered_results(self):
        client, items = self.staging_pair()
        budget = client.budget
        before = budget.commands, budget.captured_bytes
        barrier = threading.Barrier(2, timeout=4)
        homes, sizes = {}, []
        lock = threading.Lock()

        def capture(argv, **options):
            self.assertEqual(argv[1:3], ['attestation', 'verify'])
            self.assertTrue(argv[3].startswith('oci://'))
            env = options['env']
            with lock:
                first = env['GH_CONFIG_DIR'] not in homes
                homes[env['GH_CONFIG_DIR']] = (env['HOME'], env['USERPROFILE'], env['XDG_CACHE_HOME'])
            if first:
                barrier.wait()
            result = self.world(argv, **options)
            sizes.append(len(result.stdout) + len(result.stderr))
            return result

        budget._capture = capture
        result = client.verify_staging_images(items)
        self.assertEqual([row.record_sha for row in result], [row.sha for row in items])
        self.assertEqual((len(homes), len(set(homes.values()))), (2, 2))
        self.assertTrue(all(not Path(path).exists() for path in homes))
        self.assertEqual(len(sizes), 6)
        self.assertEqual((budget.commands, budget.captured_bytes), (before[0] + 6, before[1] + sum(sizes)))
        self.assertFalse(budget.failed)

    def test_staging_image_worker_failure_prevents_partial_acceptance(self):
        client, items = self.staging_pair()
        entered = threading.Barrier(2, timeout=4)
        failed = threading.Event()
        homes = []
        original = client.budget.fail
        def mark_failed(detail):
            if detail == 'command-failed':
                failed.set()
            original(detail)

        def refuse_one(argv, **options):
            homes.append(options['env']['GH_CONFIG_DIR'])
            entered.wait()
            if argv[argv.index('--source-digest') + 1] == items[0].sha:
                return rt.runtime.Capture(1, b'', b'private')
            self.assertTrue(failed.wait(4))
            return self.world(argv, **options)
        client.budget._capture = refuse_one
        with mock.patch.object(client.budget, 'fail', side_effect=mark_failed), self.assertRaises(rt.TransportRefusal) as failure:
            client.verify_staging_images(items)
        self.assertNotIn('private', str(failure.exception))
        self.assertTrue(client.budget.failed)
        self.assertEqual(client.budget._failure_category, 'command-nonzero')
        self.assertEqual(len(homes), 2)
        self.assertTrue(all(not Path(home).exists() for home in homes))
        with self.assertRaises(rt.TransportRefusal):
            client.verify_selected_images(items[1])

    def test_staging_strided_records_use_four_workers_and_keep_manifest_order(self):
        previous = 'prod-0000'
        for i in range(1, 10):
            doc = support.manifest(kind='promote', sha=str(i) * 40, images=support.NEW,
                                   previous=previous, deployed_at=f'2026-10-04T12:00:0{i}Z')
            self.world.add(doc)
            self.world.fake.attest_ship_images(doc['images'], doc['sha'])
            previous = doc['release']
        client = self.client(profile='staging-history')
        client.capture_snapshot()
        items = self.collect(client)
        self.assertEqual(len(items), 9)
        barrier = threading.Barrier(4, timeout=5)
        started, homes = [], set()
        lock = threading.Lock()
        def capture(argv, **options):
            home = options['env']['USERPROFILE']
            with lock:
                first = home not in homes
                homes.add(home)
                started.append(argv[argv.index('--source-digest') + 1])
            if first:
                barrier.wait()
            return self.world(argv, **options)
        client.budget._capture = capture
        results = client.verify_staging_images(items)
        self.assertEqual(len(homes), 4)
        self.assertTrue(all(not Path(home).exists() for home in homes))
        self.assertCountEqual(started, [item.sha for item in items for _ in range(3)])
        self.assertEqual([row.record_sha for row in results], [item.sha for item in items])

    def test_staging_worker_cannot_accept_an_unverified_manifest(self):
        client, items = self.staging_pair()
        client._verified.pop(items[0].release)
        with self.assertRaises(rt.TransportRefusal):
            client.verify_staging_images(items)
        self.assertTrue(client.budget.failed)

    def test_staging_image_workers_charge_the_same_command_limit(self):
        client, items = self.staging_pair()
        client.budget.commands = rt.MAX_COMMANDS - 1
        issued = len(self.world.calls)
        with self.assertRaises(rt.TransportRefusal):
            client.verify_staging_images(items)
        self.assertEqual(client.budget.commands, rt.MAX_COMMANDS)
        self.assertEqual(len(self.world.calls), issued + 1)
        self.assertTrue(client.budget.failed)

    def test_ordinary_client_rejects_staging_batch(self):
        client = self.client()
        with self.assertRaises(rt.TransportRefusal):
            client.verify_staging_images([])
        self.assertTrue(client.budget.failed)

    def test_staging_workers_share_remaining_bytes_even_below_one_full_output(self):
        client, items = self.staging_pair()
        available = rt.MIB
        client.budget.captured_bytes = rt.MAX_BYTES - available
        sizes = []

        def capture(argv, **options):
            self.assertEqual(options['stdout_limit'] + options['stderr_limit'], available - sum(sizes))
            result = self.world(argv, **options)
            sizes.append(len(result.stdout) + len(result.stderr))
            return result

        client.budget._capture = capture
        self.assertEqual(len(client.verify_staging_images(items)), 2)
        self.assertEqual(len(sizes), 6)
        self.assertEqual(client.budget.captured_bytes, rt.MAX_BYTES - available + sum(sizes))

    def test_staging_workers_exhausted_limit_refuses_before_launch(self):
        client, items = self.staging_pair()
        client.budget.captured_bytes = rt.MAX_BYTES - 65536
        before = client.budget.commands
        with self.assertRaises(rt.TransportRefusal):
            client.verify_staging_images(items)
        self.assertTrue(client.budget.failed)
        self.assertEqual(client.budget.commands, before)
        self.assertEqual(client.budget._failure_category, 'bound')

    def test_staging_workers_cannot_extend_the_shared_deadline(self):
        client, items = self.staging_pair()
        self.clock.now = 697
        def expire(argv, **options):
            self.assertLessEqual(options['timeout'], 0.75)
            self.clock.now = 700
            return self.world(argv, **options)
        client.budget._capture = expire
        with self.assertRaises(rt.TransportRefusal):
            client.verify_staging_images(items)
        self.assertTrue(client.budget.failed)
        self.assertEqual(client.budget._failure_category, 'deadline')

    def test_bootstrap_images_keep_actual_legacy_source_distinct(self):
        bootstrap = records.load_bootstrap()
        legacy = bootstrap["legacy_signer"]
        self.world.fake.attest_legacy_images(bootstrap["images"], legacy["source_commit"], workflow_sha=legacy["workflow_sha"])
        client = self.client()
        snapshot = client.capture_snapshot()
        self.assertEqual(self.collect(client), [])
        verified = client.verify_selected_images(None)
        self.assertEqual(verified.record_sha, bootstrap["sha"])
        self.assertEqual(set(dict(verified.source_shas).values()), {legacy["source_commit"]})
        client.recheck(snapshot, selected_tag="prod-0000", latest_tag="prod-0000")
        self.assertEqual(sum(a[1:3] == ["attestation", "verify"] for a, _ in self.world.calls), 6)

    def test_compat_capture_diagnostic_reports_only_an_owned_image_attestation(self):
        import cli

        client = self.client()
        client.capture_snapshot()
        captured = []

        def fail_command(argv, **options):
            captured.append((argv[1:3], options["timeout"], options["stdout_limit"], options["stderr_limit"]))
            return rt.runtime.bounded_command(argv, **options)

        client.budget._capture = fail_command
        ownerless = rt.OperationBudget(self.clock.now + 600, capture=fail_command, clock=self.clock)
        with mock.patch.object(rt.runtime.subprocess, "Popen", side_effect=OSError("private token and path")):
            with self.assertRaisesRegex(rt.TransportRefusal, "transport-image-verification$") as owned:
                client.verify_selected_images(None)
            with self.assertRaisesRegex(rt.TransportRefusal, "transport-capture$") as unrelated:
                ownerless.capture(["private-command"], env={}, timeout=1, stdout_limit=10, stderr_limit=10)
        self.assertEqual(captured[0], (["attestation", "verify"], 60, 4 * rt.MIB, 65536))
        self.assertEqual(len(captured), 2)
        self.assertEqual(
            cli._image_capture_failure_diagnostic(owned.exception),
            "compatibility-capture-diagnostic: phase=release-image-attestation reason=spawn",
        )
        self.assertIsNone(cli._image_capture_failure_diagnostic(unrelated.exception))
        self.assertIsNone(cli._image_capture_failure_diagnostic(
            rt.TransportRefusal("record-chain-invalid:transport-signature")))

    def test_capture_diagnostic_does_not_compare_non_string_exception_arguments(self):
        import cli

        class UntrustedValue:
            compared = False

            def __eq__(self, other):
                self.compared = True
                raise AssertionError("diagnostic evaluated an untrusted value")

        value = UntrustedValue()

        def raise_refusal():
            raise rt.TransportRefusal(value)

        try:
            raise_refusal()
        except rt.TransportRefusal as error:
            self.assertFalse(cli._owned_transport_refusal(
                error, raise_refusal.__code__, "record-chain-invalid:transport-capture",
            ))
        else:
            self.fail("expected test refusal")
        self.assertFalse(value.compared)

    def test_later_record_reusing_bootstrap_images_retains_actual_legacy_source(self):
        bootstrap = records.load_bootstrap()
        legacy = bootstrap["legacy_signer"]
        document = self.first()
        document["images"] = dict(bootstrap["images"])
        self.world.add(document)
        self.world.fake.attest_legacy_images(bootstrap["images"], legacy["source_commit"], workflow_sha=legacy["workflow_sha"])
        client = self.client()
        item = self.collect(client)[0]
        verified = client.verify_selected_images(item)
        self.assertEqual(verified.record_sha, document["sha"])
        self.assertEqual(set(dict(verified.source_shas).values()), {legacy["source_commit"]})
        self.assertNotEqual(verified.record_sha, legacy["source_commit"])

    def test_legacy_bad_link_stops_before_later_download(self):
        first = self.first()
        first["previous"] = "prod-20261003T120000Z-11111111"
        self.world.add(first); self.world.add(wire.v2())
        client = self.client()
        with self.assertRaisesRegex(common.ReleaseError, "record-chain-invalid:link"):
            records.resolve_chain(client, None, bootstrap=records.load_bootstrap(), work_dir=client.work_dir)
        downloads = [a for a, _ in self.world.calls if len(a)>4 and "/releases/assets/" in a[4]]
        self.assertEqual(len(downloads), 1)

    def test_v2_operational_guard_remains(self):
        self.world.add(wire.v2())
        client = self.client()
        with self.assertRaisesRegex(common.ReleaseError, "policy-unavailable"):
            records.resolve_chain(client, None, bootstrap=records.load_bootstrap(), work_dir=client.work_dir)

    def test_explicit_full_page_requires_empty_sentinel(self):
        self.world.fake.releases = [{"id": i+1, "tag_name": "v"+str(i)} for i in range(100)]
        self.world.fake.tags = [{"ref": "refs/tags/v"+str(i), "object": {"sha": "1"*40}} for i in range(100)]
        client = self.client()
        self.assertEqual(client.capture_snapshot().records, ())
        paths = [a[4] for a, _ in self.world.calls if a[1:4] == ["api", "--method", "GET"]]
        for endpoint in ("releases", "tags"):
            self.assertIn(rt.API+f"/{endpoint}?per_page=100&page=2", paths)

    def test_page_bound_duplicates_and_malformed_refuse(self):
        for mode in ("bound", "duplicate", "shape", "too-many", "tag-duplicate"):
            with self.subTest(mode=mode):
                world = World()
                if mode == "bound":
                    world.fake.releases = [{"id": i+1, "tag_name": "v"+str(i)} for i in range(2000)]
                elif mode == "duplicate":
                    world.fake.releases = [{"id": 1, "tag_name": "v1"}]*2
                elif mode == "tag-duplicate":
                    world.fake.tags = [{"ref":"refs/tags/v1","object":{"sha":"1"*40}}]*2
                else:
                    world.overrides[rt.API+"/releases?per_page=100&page=1"] = {} if mode == "shape" else [{"id":i+1,"tag_name":"v1"} for i in range(101)]
                client = self.client(world=world)
                with self.assertRaises(rt.TransportRefusal): client.capture_snapshot()
                before = len(world.calls)
                with self.assertRaises(rt.TransportRefusal): client.capture_snapshot()
                self.assertEqual(len(world.calls), before)

    def test_tag_type_target_stray_and_release_identity_refuse(self):
        for mode in ("annotated", "target", "stray", "repository", "asset-id", "digest"):
            with self.subTest(mode=mode):
                world = World(); doc = self.first(); world.add(doc)
                if mode == "annotated": world.fake.tags[0]["object"]["type"] = "tag"
                if mode == "target": world.overrides[rt.API+"/git/ref/tags/"+doc["release"]] = {"ref":"refs/tags/"+doc["release"],"object":{"type":"commit","sha":"9"*40}}
                if mode == "stray": world.fake.releases.clear()
                if mode == "repository": world.overrides[rt.API] = {"id": 42,"full_name":common.REPOSITORY}
                if mode == "asset-id": world.fake.releases[0]["assets"][0]["id"] = True
                if mode == "digest": world.fake.releases[0]["assets"][0]["digest"] = "private"
                with self.assertRaises(rt.TransportRefusal): self.client(world=world).capture_snapshot()

    def test_recheck_refuses_inventory_main_asset_and_exact_selection_drift(self):
        for mode in ("main", "remove", "asset", "tag", "selected-release", "selected-ref"):
            with self.subTest(mode=mode):
                world = World(); doc = self.first(); world.add(doc)
                client = self.client(world=world); snapshot = client.capture_snapshot()
                if mode == "main": world.main = "b"*40
                if mode == "remove": world.fake.releases.clear(); world.fake.tags.clear()
                if mode == "asset": world.fake.releases[0]["assets"][0]["id"] += 1
                if mode == "tag": world.fake.tags[0]["object"]["sha"] = "9"*40
                if mode == "selected-release":
                    other = copy.deepcopy(world.fake.releases[0]); other["id"] += 1
                    world.overrides[rt.API+"/releases/tags/"+doc["release"]] = other
                if mode == "selected-ref":
                    # Change only after the full snapshot comparison, when the
                    # exact selected release is fetched a second time.
                    original = world.__call__
                    def mutate(argv, **kwargs):
                        result = original(argv, **kwargs)
                        if len(argv)>4 and argv[4] == rt.API+"/releases/tags/"+doc["release"]:
                            world.fake.tags[0]["object"]["sha"] = "8"*40
                        return result
                    client.budget._capture = mutate
                with self.assertRaises(rt.TransportRefusal):
                    client.recheck(snapshot, selected_tag=doc["release"], latest_tag=doc["release"])

    def test_recheck_rejects_fabricated_equal_snapshot_and_unknown_selection(self):
        for mode in ("snapshot", "selection"):
            client = self.client(); snapshot = client.capture_snapshot()
            if mode == "snapshot": snapshot = rt.InventorySnapshot(snapshot.repository_id,snapshot.main_sha,(),())
            with self.assertRaises(rt.TransportRefusal):
                client.recheck(snapshot,selected_tag="prod-unknown" if mode=="selection" else "prod-0000",latest_tag="prod-0000")
        self.world.add(self.first())
        client=self.client();snapshot=client.capture_snapshot()
        with self.assertRaises(rt.TransportRefusal):
            client.recheck(snapshot,selected_tag="prod-0000",latest_tag="prod-0000")

    def test_routes_and_direct_signature_or_image_calls_are_closed(self):
        operations = [
            lambda c:c._run(["api","--method","POST",rt.API],code="private"),
            lambda c:c.api_list(rt.API+"/releases",code="private"),
            lambda c:c._run(["api","--method","GET","https://private.invalid"],code="private"),
            lambda c:c._run(["api","--method","GET",rt.API+"/releases/assets/1","-H","Accept: application/octet-stream","--allow-escape-sequences"],code="private"),
            lambda c:c.run(["release","create"],code="private"),
            lambda c:c.verify_file(c.work_dir/records.MANIFEST_ASSET,signer_digest="1"*40,source_digest="1"*40),
            lambda c:c.verify_image(common.IMAGE_REPOSITORY["web"],support.NEW["web"],signer_workflow=records.SHIP_SIGNER,signer_digest="1"*40,source_digest="1"*40,predicate_type=records.SLSA_PREDICATE),
        ]
        for operation in operations:
            client = self.client(); count = len(self.world.calls)
            with self.assertRaises(rt.TransportRefusal) as caught: operation(client)
            self.assertNotIn("private", str(caught.exception))
            self.assertEqual(len(self.world.calls), count)

    def test_unauthenticated_or_changed_raw_cannot_authorize_images(self):
        doc = self.first(); raw = self.world.add(doc)
        for changed in (False, True):
            client = self.client(); client.capture_snapshot()
            raw_value = raw+b" " if changed else raw
            forged = records._AuthenticatedRecord(raw_value,doc["release"],doc["sha"],hashlib.sha256(raw_value).hexdigest())
            with self.assertRaises(rt.TransportRefusal): client.verify_selected_images(forged)

    def test_owned_download_is_exclusive_and_does_not_delete_existing_files(self):
        doc = self.first(); self.world.add(doc)
        client = self.client(); client.capture_snapshot()
        directory = client.work_dir/"record-0"; directory.mkdir(); marker=directory/"keep"; marker.write_text("unchanged")
        with self.assertRaises(rt.TransportRefusal): client.download_manifest(doc["release"],directory)
        self.assertEqual(marker.read_text(),"unchanged")

    def test_download_wrong_size_hash_and_repeated_attempt_refuse(self):
        for mode in ("size", "hash", "repeat"):
            world=World();doc=self.first();raw=world.add(doc)
            if mode=="size": world.fake.releases[0]["assets"][0]["size"] += 1
            if mode=="hash": world.fake.releases[0]["assets"][0]["digest"] = "sha256:"+"0"*64
            client=self.client(world=world);client.capture_snapshot()
            if mode=="repeat": self.assertEqual(client.download_manifest(doc["release"],client.work_dir/"record-0"),raw)
            with self.assertRaises(rt.TransportRefusal): client.download_manifest(doc["release"],client.work_dir/"record-1")

    def test_manifest_changed_during_verifier_or_replaced_file_refuses(self):
        for mode in ("during", "replaced", "noncanonical"):
            world=World();doc=self.first();raw=world.add(doc)
            if mode=="noncanonical":
                world.fake.assets[doc["release"]]=json.dumps(doc,indent=1).encode()
                world.fake.releases[0]["assets"][0]["size"]=len(world.fake.assets[doc["release"]])
            client=self.client(world=world);client.capture_snapshot()
            client.download_manifest(doc["release"],client.work_dir/"record-0")
            path=client.work_dir/"record-0"/records.MANIFEST_ASSET
            if mode=="during": world.after_verify=lambda subject:Path(subject).write_bytes(b"private replacement")
            if mode=="replaced":
                old=path.with_suffix(".old");path.rename(old);path.write_bytes(raw)
            with self.assertRaises(rt.TransportRefusal): client.verify_file(path,signer_digest=doc["sha"],source_digest=doc["sha"])

    def test_tag_mismatched_direct_verification_does_not_register_raw(self):
        doc=self.first();self.world.add(doc,tag_sha="9"*40)
        client=self.client();client.capture_snapshot();client.download_manifest(doc["release"],client.work_dir/"record-0")
        with self.assertRaises(rt.TransportRefusal):
            client.verify_file(client.work_dir/"record-0"/records.MANIFEST_ASSET,signer_digest=doc["sha"],source_digest=doc["sha"])
        self.assertEqual(client._verified,{})

    def test_signature_failure_poisons_the_client(self):
        doc=self.first();self.world.add(doc,attested=False)
        client=self.client()
        with self.assertRaises(common.ReleaseError): self.collect(client)
        self.assertTrue(client.budget.failed)

    def test_certificate_mismatch_cannot_register_an_owned_manifest(self):
        doc=self.first();self.world.add(doc)
        client=self.client();original=self.world
        def wrong_certificate(argv,**options):
            result=original(argv,**options)
            if argv[1:3]==["attestation","verify"]:
                data=common.loads_strict(result.stdout)
                data[0]["verificationResult"]["signature"]["certificate"]["sourceRepositoryRef"]="refs/heads/private"
                return rt.runtime.Capture(0,common.canonical_file_bytes(data),b"")
            return result
        client.budget._capture=wrong_certificate
        with self.assertRaises(common.ReleaseError):self.collect(client)
        self.assertEqual(client._verified,{})
        self.assertTrue(client.budget.failed)

    def test_reentrant_capture_refuses_and_cannot_resume(self):
        client=self.client()
        def recursive(argv,**options):
            return client.budget.capture(argv,**options)
        client.budget._capture=recursive
        with self.assertRaises(rt.TransportRefusal):client.capture_snapshot()
        self.assertTrue(client.budget.failed)
        count=client.budget.commands
        with self.assertRaises(rt.TransportRefusal):client.capture_snapshot()
        self.assertEqual(client.budget.commands,count)

    def test_legacy_predicate_failure_poisons_the_client(self):
        world=World();bootstrap=records.load_bootstrap();legacy=bootstrap["legacy_signer"]
        world.fake.attest_legacy_images(bootstrap["images"],legacy["source_commit"],workflow_sha=legacy["workflow_sha"])
        for rows in world.fake.image_attestations.values(): rows[1]["predicate"]["phase"]="wrong"
        client=self.client(world=world)
        with self.assertRaises(rt.TransportRefusal):client.verify_selected_images(None)
        self.assertTrue(client.budget.failed)

    def test_directory_identity_and_private_transport_failure(self):
        client=self.client();old=client._config.with_name("old");client._config.rename(old);client._config.mkdir()
        count=len(self.world.calls)
        with self.assertRaises(rt.TransportRefusal):client.capture_snapshot()
        self.assertEqual(len(self.world.calls),count)
        client=self.client();self.world.nonzero=True
        with self.assertRaises(rt.TransportRefusal) as caught:client.capture_snapshot()
        self.assertNotIn("private",str(caught.exception));self.assertTrue(client.budget.failed)

    def test_single_deadline_clamps_version_pages_and_late_result(self):
        client=self.client(deadline=110)
        self.assertLessEqual(self.world.calls[0][1]["timeout"],5)
        self.clock.now=107
        client.capture_snapshot()
        self.assertTrue(all(options["timeout"]<=0.75 for _,options in self.world.calls[1:]))
        self.clock.now=110
        count=len(self.world.calls)
        with self.assertRaises(rt.TransportRefusal):client.releases()
        self.assertEqual(len(self.world.calls),count)
        clock=Clock()
        def late(argv,**options):clock.now=105;return rt.runtime.Capture(0,b"complete but late",b"")
        budget=rt.OperationBudget(105,capture=late,clock=clock)
        with self.assertRaises(rt.TransportRefusal):budget.capture(["fake"],env={},timeout=60,stdout_limit=100,stderr_limit=0)
        self.assertTrue(budget.failed)

    def test_aggregate_bounds_bad_clock_and_failure_close(self):
        for mode in ("calls","bytes","nan","backward"):
            client=self.client()
            if mode=="calls":client.budget.commands=rt.MAX_COMMANDS
            if mode=="bytes":client.budget.captured_bytes=rt.MAX_BYTES-10
            if mode=="nan":self.clock.now=float("nan")
            if mode=="backward":self.clock.now=0
            with self.assertRaises(rt.TransportRefusal):client.capture_snapshot()
            client.budget.close();client.budget.close()
            self.assertTrue(client.budget.closed)
            self.clock.now=100

    def test_oversized_and_malformed_capture_poison_without_echo(self):
        for result in (rt.runtime.Capture(0,b"x"*(4*rt.MIB+1),b""),object()):
            client=self.client();client.budget._capture=lambda *a,**kw:result
            with self.assertRaises(rt.TransportRefusal) as caught:client.capture_snapshot()
            self.assertLess(len(str(caught.exception)),100)
            self.assertTrue(client.budget.failed)

    def test_operation_profile_is_closed_readonly_and_clamps_caller_deadline(self):
        for kwargs, expected in (({}, 700), ({"profile": "default"}, 700),
                                 ({"profile": "normal-admission"}, 1000), ({"profile": "compat-forward"}, 1000)):
            budget = rt.OperationBudget(2000, capture=self.world, clock=self.clock, **kwargs)
            self.assertEqual(budget._deadline, expected)
            self.assertEqual(budget.profile, kwargs.get("profile", "default"))
            with self.assertRaises(AttributeError): budget.profile = "normal-admission"
        for profile in ("default", "normal-admission", "compat-forward"):
            budget = rt.OperationBudget(450, capture=self.world, clock=self.clock, profile=profile)
            self.assertEqual(budget._deadline, 450)
        self.assertEqual(self.world.calls, [])

    def test_invalid_operation_profile_refuses_before_clock_or_capture(self):
        class Derived(str): pass
        for profile in (None, True, 900, "normal", "outage", "rollback", "DEFAULT", [], {},
                        Derived("normal-admission")):
            with self.subTest(profile=profile):
                clock = mock.Mock(side_effect=AssertionError("unexpected clock"))
                capture = mock.Mock(side_effect=AssertionError("unexpected capture"))
                with self.assertRaisesRegex(rt.TransportRefusal, "transport-profile$"):
                    rt.OperationBudget(2000, capture=capture, clock=clock, profile=profile)
                clock.assert_not_called(); capture.assert_not_called()

    def test_normal_operation_profile_preserves_call_tail_and_sticky_expiry(self):
        captures = []
        def capture(argv, **options):
            captures.append((argv, options))
            return rt.runtime.Capture(0, b"complete", b"")
        budget = rt.OperationBudget(2000, capture=capture, clock=self.clock, profile="normal-admission")
        self.clock.now = 997
        budget.capture(["fake"], env={}, timeout=30, stdout_limit=100, stderr_limit=0)
        self.assertEqual(captures[0][1]["timeout"], 3 - rt.CLEANUP_RESERVE)
        self.assertEqual((budget.commands, budget.captured_bytes), (1, 8))
        self.clock.now = 1000
        with self.assertRaisesRegex(rt.TransportRefusal, "transport-deadline$"): budget.remaining()
        self.assertEqual(budget._failure_category, "deadline")
        self.clock.now = 100
        with self.assertRaisesRegex(rt.TransportRefusal, "transport-closed$"): budget.remaining()
        self.assertEqual(len(captures), 1)

    def test_normal_operation_profile_cannot_expand_call_or_byte_allowance(self):
        for cap in ("calls", "bytes"):
            capture = mock.Mock(side_effect=AssertionError("capture exceeded shared cap"))
            budget = rt.OperationBudget(2000, capture=capture, clock=self.clock, profile="normal-admission")
            if cap == "calls": budget.commands = rt.MAX_COMMANDS
            else: budget.captured_bytes = rt.MAX_BYTES - 4096
            with self.assertRaisesRegex(rt.TransportRefusal, "transport-bound$"):
                budget.capture(["fake"], env={}, timeout=30, stdout_limit=100, stderr_limit=4096)
            self.assertTrue(budget.failed)
            self.assertEqual(budget._failure_category, "bound")
            capture.assert_not_called()

    def test_shared_budget_counts_real_disposable_git_and_restores_scope(self):
        repo=support.TempRepo(self.root/"repo")
        base=repo.commit({"README.md":"one\n"})
        head=repo.commit({"README.md":"two\n"})
        git=Path(shutil.which("git")).resolve()
        world=self.world
        def capture(argv,**options):
            return rt.runtime.bounded_command(argv,**options) if argv[0]==str(git) else world(argv,**options)
        budget=rt.OperationBudget(time.monotonic()+90,capture=capture)
        config=self.root/"config-real";work=self.root/"work-real";config.mkdir();work.mkdir()
        client=rt.ReleaseGh(self.binary,support.GH_TOKEN,config,work,budget=budget)
        snapshot=client.capture_snapshot();before=budget.commands
        reader=source_git.ImmutableGit(repo.root,git,limits=source_git.Limits(seconds=budget.remaining()),
                                       capture=budget.capture,clock=budget.clock)
        with reader.operation():
            self.assertEqual(reader.output(repo.root,["cat-file","-t",head],code="ignored"),b"commit\n")
            self.assertEqual(reader.output(repo.root,["merge-base",base,head],code="ignored"),base.encode()+b"\n")
            self.assertEqual(reader.read_blob(head,"README.md"),b"two\n")
        self.assertGreater(budget.commands,before)
        self.assertIsNone(records._GIT_OUTPUT_TRANSPORT.get())
        client.recheck(snapshot,selected_tag="prod-0000",latest_tag="prod-0000")
        self.assertGreater(budget.captured_bytes,0);budget.close()


if __name__ == "__main__":
    unittest.main()
