"""Offline source-policy checks. Native generator CI and Compatibility remain mandatory."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest import mock

import schema_change as sc


BASE, SIDE, HEAD = ("a" * 40, "b" * 40, "c" * 40)
PARENT = "SeedSystemRolesForAllOrgs"
CHILD = PARENT + "/legacy-super-admin-update"
REVISIONS = {"SeedPermissionsAndRoles": 2, PARENT: 3, CHILD: 3,
             PARENT + "/seedSystemRolesForOrg": 2, PARENT + "/FixSystemRolePermissions": 2}
BOOTSTRAP = ("CreateDefaultAdmin", "BackfillChatbotFlowGraph")
PERMISSION = {"resource": "chat", "action": "export", "description": "Export chat conversations"}
MIGRATION = ("29dacddb78abc1531a23f6b82be64f7b1609442c1dd751901e11ea5f8e0421be",
             "990133ff8e3afc1e0f5cadde820d59db88f730e01ff0f3dfd14434f4e73b8142")
INVENTORY = ("af0a2e50e457abcb42dd9f9700b8c5ccf15bb23bc4d47aaae3b5e14a3f91d2ed",
             "524660bbccdc5683d8bbb3b8b745aecdc65f4b8c858222d6afd4d37a4afd20e3")
ROLES = "internal/models/roles.go"
GENERATOR = "internal/dbcatalog/registry/registry_test.go"


def wire(doc):
    return (json.dumps(doc, indent=2) + "\n").encode()


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.repo = sc._Repository(Path("."))
        self.before = {"version": 0, "permissions": [
            {"resource": "fixture", "action": str(n)} for n in range(141)],
            "system_role_permissions": {"admin": ["chat:write"], "manager": [], "agent": []}}
        self.before["permissions"][43] = {"resource": "chat", "action": "write"}
        self.after = deepcopy(self.before)
        self.after["permissions"].insert(44, PERMISSION.copy())
        self.old = []
        for name in [*REVISIONS, *BOOTSTRAP, *("other" + str(i) for i in range(14))]:
            row = dict(id=name, rev=REVISIONS.get(name, 1), func="fixture." + name.split("/")[0],
                       kind="seed-reconciler" if name in REVISIONS else "baseline-pre-ledger",
                       baseline=True, idempotent=name == CHILD, n1_safe=False, requires_gates=[],
                       closure_files=["internal/models/roles.go"], closure_sha256="1" * 64)
            if "/" in name:
                row["parent"] = PARENT
            self.old.append(row)
        self.new = deepcopy(self.old)
        for row in self.new:
            if row["id"] in REVISIONS:
                row["rev"] += 1
            if row["id"] in REVISIONS or row["id"] in BOOTSTRAP:
                row["closure_sha256"] = "2" * 64
        self.manifest = dict(version=1, roots=sc.MIGRATION_ROOTS, closure_files=["internal/models/roles.go"],
                             closure_sha256=MIGRATION[0])
        self.updated = dict(self.manifest, closure_sha256=MIGRATION[1])
        self.legacy = sc.Classification("data", True, ("migration-path-changed:closure",), ())
        self.policy = sc.PolicyClassification("data", True, (), (), ("generated migration closure changed",),
                                              ("compat-required", "generated-migration-closure-ci"))
        self.populate()

    def populate(self):
        for rev, seeds, rows, migration in ((BASE, self.before, self.old, self.manifest),
                                            (HEAD, self.after, self.new, self.updated)):
            for path, doc in ((sc.SEEDS, seeds), (sc.REGISTRY, rows), (sc.MIGRATION_PATH, migration)):
                self.repo.cache[rev, path] = wire(doc)
            self.repo.cache[rev, ROLES] = b"package models\n"
            self.repo.cache[rev, GENERATOR] = b"package registry\n"

    def test_exact_delta_and_generator_inputs(self):
        self.assertEqual(sc._CI_CHAT_EXPORT_STATES, INVENTORY)
        self.assertEqual(sc._CI_CHAT_EXPORT_REVISIONS, REVISIONS)
        self.assertEqual(sc._CI_CHAT_EXPORT_MIGRATION, MIGRATION)
        sc._ci_chat_export_delta(self.repo, BASE, HEAD)

    def test_default_grants_additional_keys_and_unrelated_meta_are_not_eligible(self):
        for change in ("admin", "manager", "agent", "other", "extra", "description", "duplicate", "missing"):
            with self.subTest(change=change):
                doc = deepcopy(self.after)
                if change in ("admin", "manager", "agent"):
                    doc["system_role_permissions"][change].append("chat:export")
                elif change == "other":
                    doc["version"] = 1
                elif change == "extra":
                    doc["permissions"].append({"resource": "other", "action": "read"})
                elif change == "description":
                    doc["permissions"][44]["description"] = "Different"
                elif change == "duplicate":
                    doc["permissions"][43] = PERMISSION
                else:
                    doc = self.before
                self.repo.cache[HEAD, sc.SEEDS] = wire(doc)
                with self.assertRaises(sc._Invalid):
                    sc._ci_chat_export_delta(self.repo, BASE, HEAD)

    def test_every_revised_or_bootstrap_step_is_mandatory(self):
        for i, row in enumerate(self.new[:7]):
            for key, value in (("rev", row["rev"] + 1), ("closure_sha256", "1" * 64),
                               ("closure_files", ["internal/database/other.go"]), ("n1_safe", True)):
                with self.subTest(step=row["id"], key=key):
                    changed = deepcopy(self.new)
                    changed[i][key] = value
                    self.repo.cache[HEAD, sc.REGISTRY] = wire(changed)
                    with self.assertRaises(sc._Invalid):
                        sc._ci_chat_export_delta(self.repo, BASE, HEAD)
        for i in range(5):
            with self.subTest(stale=self.old[i]["id"]):
                changed = deepcopy(self.new)
                changed[i]["rev"] -= 1
                self.repo.cache[HEAD, sc.REGISTRY] = wire(changed)
                with self.assertRaises(sc._Invalid):
                    sc._ci_chat_export_delta(self.repo, BASE, HEAD)

    def test_pairing_and_unrelated_changes(self):
        for key, value in (("parent", "SeedPermissionsAndRoles"), ("closure_sha256", "8" * 64)):
            changed = deepcopy(self.new)
            next(r for r in changed if r["id"] == CHILD)[key] = value
            self.repo.cache[HEAD, sc.REGISTRY] = wire(changed)
            with self.assertRaises(sc._Invalid):
                sc._ci_chat_export_delta(self.repo, BASE, HEAD)
        changed = deepcopy(self.new)
        changed[-1]["rev"] += 1
        self.repo.cache[HEAD, sc.REGISTRY] = wire(changed)
        with self.assertRaises(sc._Invalid):
            sc._ci_chat_export_delta(self.repo, BASE, HEAD)
        self.populate()
        for change in (self.manifest, dict(self.updated, closure_sha256="9" * 64),
                       dict(self.updated, closure_files=["internal/database/other.go"])):
            self.repo.cache[HEAD, sc.MIGRATION_PATH] = wire(change)
            with self.assertRaises(sc._Invalid):
                sc._ci_chat_export_delta(self.repo, BASE, HEAD)
        self.populate()
        with self.assertRaises(sc._Invalid):
            sc._ci_chat_export_delta(self.repo, HEAD, BASE)

    def test_incomplete_targets_cannot_fall_through_to_clean_legacy(self):
        self.repo.cache[HEAD, ROLES] = b'{Resource: ResourceChat, Action: ActionExport, Description: "Export chat conversations"}'
        for path in (ROLES, sc.SEEDS, sc.REGISTRY, sc.MIGRATION_PATH):
            with self.subTest(path=path), mock.patch.object(sc, "changed_paths", return_value=[("M", path)]):
                self.assertTrue(sc._ci_chat_export_changed(self.repo, BASE, HEAD))
                self.assertTrue(sc._ci_chat_export_changed(self.repo, HEAD, BASE))
        with mock.patch.object(sc, "changed_paths", return_value=[("M", "docs/example.md")]):
            self.assertFalse(sc._ci_chat_export_changed(self.repo, BASE, HEAD))

    def test_partial_bootstrap_changed_generated_and_reordered_permission_are_reserved(self):
        for name, digest in (("CreateDefaultAdmin", "4ed81849a047b32713afbd59654efb59ee754ba993694b0fceb7e9e6e8b1d191"),
                             ("BackfillChatbotFlowGraph", "b28fd4fd623fdd90f49bfc387e8b0be824c971ddb8b0d7a2bc4f7f64b20bb810")):
            rows = deepcopy(self.old)
            next(row for row in rows if row["id"] == name)["closure_sha256"] = digest
            self.repo.cache[HEAD, sc.REGISTRY] = wire(rows)
            with self.subTest(name=name), mock.patch.object(sc, "changed_paths", return_value=[("M", sc.REGISTRY)]):
                self.assertTrue(sc._ci_chat_export_changed(self.repo, BASE, HEAD))
        self.after["permissions"][44] = {"action": "export", "resource": "chat"}
        self.repo.cache[HEAD, sc.SEEDS] = wire(self.after)
        with mock.patch.object(sc, "changed_paths", return_value=[("M", sc.SEEDS)]):
            self.assertTrue(sc._ci_chat_export_changed(self.repo, BASE, HEAD))

    def test_later_unrelated_hash_refresh_keeps_ordinary_rules(self):
        self.repo.cache[BASE, sc.MIGRATION_PATH] = wire(self.updated)
        self.repo.cache[HEAD, sc.MIGRATION_PATH] = wire(dict(self.updated, closure_sha256="f" * 64))
        with mock.patch.object(sc, "changed_paths", return_value=[("M", sc.MIGRATION_PATH)]):
            self.assertFalse(sc._ci_chat_export_changed(self.repo, BASE, HEAD))

    def test_public_guard_reserves_partial_introduction_without_waiving_other_failures(self):
        with mock.patch.object(sc, "_Repository", return_value=self.repo), \
             mock.patch.object(sc, "_classify", return_value=sc.Classification("none", False, (), ())) as legacy, \
             mock.patch.object(sc, "changed_paths", return_value=[("M", sc.SEEDS)]), \
             mock.patch.object(sc, "_pr18_verification_repair_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_managed_owner_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_run_metadata_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_managed_replication_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_planner_public_owner_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_observer_changed", return_value=False):
            self.assertEqual(sc.check_ci_source(Path("."), BASE, HEAD), ("chat-export-seed-incomplete",))
            legacy.return_value = self.legacy._replace(reasons=("guarded-tree:other", "migration-path-changed:closure"))
            with mock.patch.object(self.repo, "_tree", return_value=b""):
                self.assertEqual(sc.check_ci_source(Path("."), BASE, HEAD), legacy.return_value.reasons)

    def test_physical_digest_binds_caps_coordinator_and_generator_without_changing_other_rules(self):
        extra = (sc._CI_SEED_BINDINGS, GENERATOR)

        def digest(path, value, *, extended=True):
            row = b"100644 blob " + value * 40 + b"\t" + path.encode() + b"\0"
            with mock.patch.object(sc, "_git", return_value=row):
                return sc._ci_inventory_source_digest(self.repo, BASE, extra_files=extra if extended else ())

        for path in (*extra, "internal/dbcatalog/registry/closure_caps.json",
                     "internal/dbcatalog/registry/migration_path_test.go", sc.CATALOG, sc.HISTORY, sc.GLOBALS,
                     sc.DORMANT, sc.MIGRATION_PATH, sc.SEEDS, sc.REGISTRY, ROLES, "go.mod", "go.sum"):
            with self.subTest(path=path):
                self.assertNotEqual(digest(path, b"a"), digest(path, b"b"))
                if path in extra:
                    self.assertEqual(digest(path, b"a", extended=False), digest(path, b"b", extended=False))

    def test_malformed_unrelated_manifest_does_not_replace_the_original_failure(self):
        self.repo.cache[HEAD, sc.MIGRATION_PATH] = b'["unexpected"]'
        with mock.patch.object(sc, "_Repository", return_value=self.repo), \
             mock.patch.object(sc, "_classify", return_value=self.legacy._replace(reasons=("classifier-invalid:migration",))), \
             mock.patch.object(sc, "changed_paths", return_value=[("M", sc.MIGRATION_PATH)]), \
             mock.patch.object(sc, "_pr18_verification_repair_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_managed_owner_changed", return_value=False), \
             mock.patch.object(sc, "_pr18_observer_changed", return_value=False), \
             mock.patch.object(self.repo, "_tree", return_value=b""):
            self.assertEqual(sc.check_ci_source(Path("."), BASE, HEAD), ("classifier-invalid:migration",))

    def test_only_the_reviewed_source_and_one_atomic_transition(self):
        def graph(_root, args):
            if args[0] == "rev-list":
                return f"{SIDE} {BASE}\n{HEAD} {BASE} {SIDE}\n".encode()
            self.assertEqual(args[:3], ["show", "-s", "--format=%P"])
            return (BASE + ((" " + SIDE) if args[3] == HEAD else "") + "\n").encode()

        pins = {BASE: INVENTORY[0], SIDE: INVENTORY[1], HEAD: INVENTORY[1]}

        def digest(repo, rev, *, extra_files):
            self.assertEqual(set(extra_files), {GENERATOR, sc._CI_SEED_BINDINGS})
            return pins[rev]

        with mock.patch.object(sc, "_ci_inventory_source_digest", side_effect=digest), \
             mock.patch.object(sc, "changed_paths", return_value=[("M", sc.SEEDS)]), \
             mock.patch.object(sc, "_git", side_effect=graph), \
             mock.patch.object(sc, "_classify_v2", return_value=self.policy) as policy:
            sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy)
            for rev in (BASE, SIDE, HEAD):
                with self.subTest(unreviewed=rev), mock.patch.dict(pins, {rev: "e" * 64}):
                    with self.assertRaises(sc._Invalid):
                        sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy)
            for change in (dict(reasons=("other",)), dict(dormant=False), dict(kind="none"),
                           dict(requirements=("compat-required",)), dict(migration_changes=())):
                policy.return_value = self.policy._replace(**change)
                with self.subTest(change=change), self.assertRaises(sc._Invalid):
                    sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy)
            policy.return_value = self.policy
            for reasons in ((), ("migration-path-changed:closure", "other")):
                with self.assertRaises(sc._Invalid):
                    sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy._replace(reasons=reasons))

    def test_older_pairs_cannot_be_reused_or_mixed_into_this_transition(self):
        previous = (
            ("af0a2e50e457abcb42dd9f9700b8c5ccf15bb23bc4d47aaae3b5e14a3f91d2ed",
             "ece11bbe9c8963f2df71340f2535bc87e394ba97db37c1fc1c4f34d8e7fd7dca"),
            ("af0a2e50e457abcb42dd9f9700b8c5ccf15bb23bc4d47aaae3b5e14a3f91d2ed",
             "8903fc7f3a3e073144ae08f5933642b28a37320f5dd7fbab73f803a727037ffc"),
            ("ac6d4baf713adef847e26e7623e5b15bd06006e2c95ba853e43c41c05d3c0a7c",
             "367cac2bec33d05a28515d338f917e7d5c9455ebfc67face3a6e5d09a78589e8"),
            ("28c262940f1ed89207a32560a7936e086935b053672e226262ab4240fca622df",
             "f99824fd284e20c325746bb829f5efbb6776550311fb373fdf0fce4ae3629f73"),
        )
        pairs = (*previous, INVENTORY)
        with mock.patch.object(sc, "changed_paths", return_value=[("M", sc.SEEDS)]), \
             mock.patch.object(sc, "_ci_inventory_history") as history:
            for before, _ in pairs:
                for _, after in pairs:
                    if (before, after) == INVENTORY:
                        continue
                    with self.subTest(before=before, after=after), \
                         mock.patch.object(sc, "_ci_inventory_source_digest", side_effect=(before, after)), \
                         self.assertRaises(sc._Invalid):
                        sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy)
            history.assert_not_called()

    def test_separate_introductions_and_reverted_export_are_rejected(self):
        # These are labels in the fixture graph. No Git repository is consulted.
        other = "d" * 40
        for kind in ("inherited", "double", "reverted"):
            with self.subTest(history=kind):
                parents = {SIDE: BASE, other: SIDE if kind == "reverted" else BASE,
                           HEAD: other if kind == "reverted" else SIDE + " " + other}
                pins = {BASE: INVENTORY[0], SIDE: INVENTORY[1], HEAD: INVENTORY[1],
                        other: INVENTORY[1] if kind == "double" else INVENTORY[0]}

                def graph(_root, args):
                    if args[0] == "rev-list":
                        return "".join(f"{rev} {chain}\n" for rev, chain in parents.items()).encode()
                    self.assertEqual(args[:3], ["show", "-s", "--format=%P"])
                    return (parents[args[3]] + "\n").encode()

                def digest(_repo, rev, *, extra_files):
                    return pins[rev]

                with mock.patch.object(sc, "changed_paths", return_value=[("M", sc.SEEDS)]), \
                     mock.patch.object(sc, "_ci_inventory_source_digest", side_effect=digest), \
                     mock.patch.object(sc, "_git", side_effect=graph), \
                     mock.patch.object(sc, "_classify_v2", return_value=self.policy):
                    if kind == "inherited":
                        sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy)
                    else:
                        with self.assertRaises(sc._Invalid):
                            sc._ci_chat_export_transition(self.repo, BASE, HEAD, self.legacy)

    def test_permission_introduction_rejects_an_already_granted_default_role(self):
        for role in ("admin", "manager", "agent"):
            with self.subTest(role=role):
                for rev, seed in ((BASE, self.before), (HEAD, self.after)):
                    doc = deepcopy(seed)
                    doc["system_role_permissions"][role].append("chat:export")
                    self.repo.cache[rev, sc.SEEDS] = wire(doc)
                with self.assertRaises(sc._Invalid):
                    sc._ci_chat_export_delta(self.repo, BASE, HEAD)


if __name__ == "__main__":
    unittest.main()
