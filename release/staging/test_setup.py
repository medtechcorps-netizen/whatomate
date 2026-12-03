"""Synthetic staging/provider tests. These tests perform no network requests."""
import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import setup
import ship
import test_ship_production
import test_ship_support as support
import test_stage_workflow as workflow

PG = "11111111-1111-4111-8111-111111111111"
VK = "22222222-2222-4222-8222-222222222222"
VPC = "33333333-3333-4333-8333-333333333333"
APP = "44444444-4444-4444-8444-444444444444"
DEPLOY = "55555555-5555-4555-8555-555555555555"
ORG = "66666666-6666-4666-8666-666666666666"
RESTORED = "77777777-7777-4777-8777-777777777777"
SOURCE = "a" * 40
SECRET = "synthetic-secret-must-never-reach-output"


class FakeRunner:
    root = setup.ROOT

    def __init__(self):
        self.calls, self.writes, self.apps, self.containers = [], [], [], []
        self.team = {"name": "ReReply Staging", "uuid": "opaque-staging-team-identity"}
        self.dirty = False
        self.head = SOURCE
        self.remote = SOURCE
        self.cluster_inventory = [
            {"id": PG, "name": "rereply-staging-pg", "engine": "pg", "version": "17", "status": "online", "region": "sgp1", "private_network_uuid": VPC},
            {"id": VK, "name": "rereply-staging-valkey", "engine": "valkey", "status": "online", "region": "sgp1", "private_network_uuid": VPC}]
        self.rules = {PG: [{"type": "ip_addr", "value": "198.51.100.8"}], VK: [{"type": "ip_addr", "value": "198.51.100.8"}]}
        self.spec = None
        self.fail_command = None
        self.deployment_response_missing = False
        self.health_ok = True

    def git(self, *args):
        if args[0] == "status": return " M changed" if self.dirty else ""
        if args == ("rev-parse", "HEAD"): return self.head
        if args == ("rev-parse", "origin/main"): return SOURCE
        return ""

    def run(self, args, *, input=None, timeout=180):
        self.calls.append(list(args))
        if args[0] == "gh" and args[1] == "api": return json.dumps({"sha": self.remote}).encode()
        if args[0] == "whoami": return b'"user","S-1-5-21-123-456-789-1001"'
        if args[0] == "docker": self.containers.append((args, input))
        if self.fail_command == args[0]: raise setup.Refused("command-failed-or-ambiguous")
        return b"[]"

    def do(self, config, *args, input=None):
        self.calls.append(list(args))
        if args == ("account", "get"): return [{"status": "active", "team": self.team}]
        if args == ("apps", "list"): return copy.deepcopy(self.apps)
        if args == ("databases", "list"): return copy.deepcopy(self.cluster_inventory)
        if args[:3] == ("databases", "firewalls", "list"): return copy.deepcopy(self.rules[args[3]])
        if args[:3] == ("databases", "firewalls", "replace"):
            self.writes.append(args)
            self.rules[args[3]] = [dict(zip(("type", "value"), rule.split(":", 1))) for rule in args[5].split(",")]
            assert self.rules[args[3]]
            return None
        if args[:2] == ("databases", "connection"):
            return [{"ssl": True, "host": "staging.invalid", "port": 25060, "uri": "rediss://default:" + SECRET + "@staging.invalid:25061"}]
        if args[:3] == ("databases", "user", "get"): return [{"name": args[4], "password": SECRET}]
        if args[:2] in (("apps", "create"), ("apps", "update")):
            self.writes.append(args)
            self.spec = json.loads(input)
            self.apps = [{"id": APP, "spec": self.spec}]
            result = {"id": APP}
            if not self.deployment_response_missing: result["pending_deployment"] = {"id": DEPLOY}
            return [result]
        if args[:2] == ("apps", "get"):
            return [{"id": APP, "spec": self.spec, "default_ingress": "https://staging-fixture.ondigitalocean.app",
                     "updated_at": "2026-11-27T12:00:10Z",
                     "active_deployment": {"id": DEPLOY, "phase": "ACTIVE"}}]
        if args[:2] == ("apps", "get-deployment"):
            return [{"id": DEPLOY, "phase": "ACTIVE", "spec": self.spec,
                     "jobs": [{"name": "rereply-rls-migrate", "phase": "SUCCEEDED", "source_image_digest": "sha256:" + "b" * 64}]}]
        raise AssertionError("unexpected synthetic command")

    def health(self, origin):
        if not self.health_ok: raise setup.Refused("health-failed")


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.config = self.base / "doctl.yaml"
        self.config.write_text('access-token: ""\nauth-contexts:\n  rereply-staging: synthetic-staging-token\ncontext: rereply-staging\n')
        self.target = {"schema_version": 1, "team_sha256": setup.digest("opaque-staging-team-identity"), "postgres_id": PG, "valkey_id": VK, "vpc_id": VPC}
        self.images = {"source_sha": SOURCE, "graph-stub": "ghcr.io/medtechcorps-netizen/rereply-staging-graph-stub@sha256:" + "c" * 64,
                       "bootstrap": "ghcr.io/medtechcorps-netizen/rereply-staging-bootstrap@sha256:" + "d" * 64}
        self.runner = FakeRunner()
        self.kit = setup.Setup(self.runner, self.config, self.target, self.images, self.base / "rereply-staging" / "state.json")
        self.kit.latest = setup.release_record.Entry("prod-example", "promote", SOURCE, {key: "sha256:" + "b" * 64 for key in ("web", "meta-relay", "gmail-relay")}, "f" * 64, "", None, None, False, {})
        self.env = mock.patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def bootstrap(self):
        self.kit.preflight()
        self.kit.db("198.51.100.8")

    def assert_refused_without_writes(self, code, call=None):
        with self.assertRaisesRegex(setup.Refused, code):
            (call or self.kit.preflight)()
        self.assertEqual(self.runner.writes, [])
        self.assertEqual(self.runner.containers, [])

    def test_ambient_credentials_and_context_fail_before_reading_provider(self):
        for key in setup.AMBIENT:
            with self.subTest(key=key), mock.patch.dict(os.environ, {key: ""}):
                self.assert_refused_without_writes("ambient-digitalocean")
        self.assertEqual(self.runner.calls, [])

    def test_other_context_and_global_token_are_refused(self):
        self.config.write_text("auth-contexts:\n  rereply-staging: token\n  production: another-token\ncontext: rereply-staging\n")
        self.assert_refused_without_writes("staging-config-contexts")
        self.config.write_text("access-token: synthetic-token\nauth-contexts:\n  rereply-staging: token\ncontext: rereply-staging\n")
        self.assert_refused_without_writes("global-token")

    def test_dirty_and_stale_main_are_refused(self):
        self.runner.dirty = True
        self.assert_refused_without_writes("checkout-dirty")
        self.runner.dirty = False
        self.runner.remote = "e" * 40
        self.assert_refused_without_writes("checkout-not-current-main")
        self.runner.remote = SOURCE
        self.runner.head = "e" * 40
        self.assert_refused_without_writes("checkout-not-main")

    def test_wrong_team_is_refused(self):
        self.runner.team["uuid"] = "wrong-team"
        self.assert_refused_without_writes("wrong-staging-team")

    def test_visible_production_app_or_cluster_is_refused(self):
        self.runner.apps = [{"id": APP}]
        self.kit.production["app_id_sha256"] = setup.digest(APP)
        self.assert_refused_without_writes("production-app-visible")
        self.runner.apps = []
        self.kit.production["postgres"]["cluster_name_sha256"] = setup.digest("rereply-staging-pg")
        self.assert_refused_without_writes("production-cluster-visible")

    def test_wrong_vpc_and_missing_cluster_are_refused(self):
        self.runner.cluster_inventory[0]["private_network_uuid"] = APP
        self.assert_refused_without_writes("staging-cluster-shape")
        self.runner.cluster_inventory = []
        self.assert_refused_without_writes("staging-cluster-missing")

    def test_operator_ip_must_be_in_both_nonempty_firewalls(self):
        self.kit.preflight()
        self.runner.rules[VK] = [{"type": "ip_addr", "value": "198.51.100.9"}]
        self.assert_refused_without_writes("add-operator-ip", lambda: self.kit.db("198.51.100.8"))
        self.runner.rules[VK] = []
        self.assert_refused_without_writes("trusted-sources-empty", lambda: self.kit.db("198.51.100.8"))

    def test_db_has_no_provider_writes_and_passes_secrets_only_on_stdin(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr): self.bootstrap()
        self.assertEqual(self.runner.writes, [])
        self.assertEqual(len(self.runner.containers), 2)
        for argv, config in self.runner.containers:
            self.assertNotIn(SECRET, str(argv))
            self.assertIn(SECRET.encode(), config)
            self.assertIn("/dev/stdin", argv)
        self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())
        self.assertTrue(self.kit.state["database_verified"])
        self.assertFalse(list(self.base.rglob("*.toml")))

    def test_app_finishes_with_exact_app_firewalls_never_empty(self):
        self.bootstrap()
        self.kit.app()
        for cluster in (PG, VK): self.assertEqual(self.runner.rules[cluster], [{"type": "app", "value": APP}])
        self.assertEqual(self.kit.state["origin_sha256"], setup.digest("https://staging-fixture.ondigitalocean.app"))
        self.assertEqual(self.kit.state["canary"]["stub_origin"], "https://staging-fixture.ondigitalocean.app/_stub")
        self.assertFalse(self.kit.state.get("pending_operation"))

    def prepare_restore(self):
        self.bootstrap()
        self.kit.app()
        self.runner.writes.clear()
        self.runner.calls.clear()
        self.runner.containers.clear()
        self.runner.cluster_inventory.append(dict(self.runner.cluster_inventory[0], id=RESTORED, name="pitr-hour-one"))
        self.runner.rules[RESTORED] = [{"type": "app", "value": APP}]
        self.kit.staging_pins = {"schema_version": 1, "profile": "staging",
                                 "team_uuid_sha256": self.target["team_sha256"], "app_id_sha256": setup.digest(APP)}
        self.kit.verify_images = mock.Mock()
        self.fake_do = self.runner.do

        def restored_data(config, *args, **kwargs):
            reply = self.fake_do(config, *args, **kwargs)
            if args == ("databases", "connection", RESTORED, "--private"):
                reply[0]["host"] = "private-restored.staging.invalid"
            if args[:4] == ("databases", "user", "get", RESTORED):
                reply[0]["password"] = SECRET + "/@" + args[4]
            return reply
        self.runner.do = restored_data

    def test_restore_plan_changes_both_bindings_and_three_role_urls_only_in_memory(self):
        self.prepare_restore()
        before = self.kit.state_path.read_bytes()
        newer = "sha256:" + "e" * 64
        for component in self.runner.spec["services"] + self.runner.spec["jobs"]:
            if component["name"] == "meta-relay":
                component["image"]["digest"] = newer
        old_spec = copy.deepcopy(self.runner.spec)
        inspect_transform = setup.restore_spec
        def verify_transform(spec, name, urls):
            result = inspect_transform(spec, name, urls)
            self.assertEqual({db["cluster_name"] for db in result["databases"]}, {"pitr-hour-one"})
            for group in ("services", "jobs"):
                for component in result[group]:
                    for env in component["envs"]:
                        if env["key"] in ("WHATOMATE_DATABASE__URL", "WHATOMATE_DATABASE__MIGRATION_URL"):
                            role = "doadmin" if env["key"].endswith("MIGRATION_URL") else "rereply_app"
                            self.assertEqual(env["type"], "SECRET")
                            self.assertEqual(env["value"], f"postgresql://{role}:{SECRET}%2F%40{role}@private-restored.staging.invalid:25060/rereply?sslmode=require")
            self.assertEqual(len(setup.stage_contract.spec_images.changed_leaf_pointers(spec, result)), 5)
            return result
        target_file, image_file = self.base / "target.json", self.base / "images.json"
        target_file.write_text(json.dumps(self.target))
        image_file.write_text(json.dumps(self.images))
        output = io.StringIO()
        with (mock.patch.object(setup.Path, "home", return_value=self.base),
              mock.patch.object(setup, "Setup", return_value=self.kit),
              mock.patch.object(setup, "restore_spec", side_effect=verify_transform), contextlib.redirect_stdout(output)):
            result = setup.main(["restore-switch", "--plan", "--target", str(target_file), "--images", str(image_file),
                                 "--private-file", str(self.kit.state_path), "--doctl-config", str(self.config),
                                 "--restored-postgres-id", RESTORED, "--team-sha256", self.target["team_sha256"]])
        self.assertEqual(result, 0)
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["source_postgres_id_sha256"], setup.digest(PG))
        self.assertEqual(plan["restored_postgres_id_sha256"], setup.digest(RESTORED))
        self.assertEqual(plan["deployment_id_sha256"], setup.digest(DEPLOY))
        self.assertEqual(plan["images"]["meta-relay"], newer)
        self.assertFalse(plan["protected_stage_eligible"])
        self.assertNotIn("pitr", plan)
        self.assertIn("pitr-source-and-time-evidence", plan["outstanding"])
        self.assertNotEqual(plan["before_public_spec_sha256"], plan["planned_public_spec_sha256"])
        self.assertEqual(before, self.kit.state_path.read_bytes())
        self.assertEqual(self.runner.spec, old_spec)
        self.assertEqual(self.runner.writes, [])
        self.assertEqual(self.runner.containers, [])
        for sensitive in (SECRET, APP, RESTORED, PG, "private-restored", "postgresql://"):
            self.assertNotIn(sensitive, output.getvalue())
        self.assertNotIn(SECRET, str(self.runner.calls))

    def test_restore_refuses_wrong_team_or_ambiguous_inventory_before_credentials(self):
        self.prepare_restore()
        def check(code, team=None, cluster=RESTORED):
            self.runner.calls.clear()
            with self.assertRaisesRegex(setup.Refused, code):
                self.kit.restore_plan(team or self.target["team_sha256"], cluster)
            self.assertFalse(any(a[:2] == ["databases", "connection"] for a in self.runner.calls))
            self.assertEqual(self.runner.writes, [])
        check("restore-team", team="0" * 64)
        check("restore-cluster-id", cluster=PG)
        self.kit.staging_pins["app_id_sha256"] = setup.digest(VPC)
        check("restore-app-id")
        self.kit.staging_pins["app_id_sha256"] = setup.digest(APP)
        self.runner.rules[RESTORED] = [{"type": "ip_addr", "value": "198.51.100.8"}]
        check("restore-firewall")
        self.runner.rules[RESTORED] = [{"type": "app", "value": APP}]
        self.runner.cluster_inventory[-1]["private_network_uuid"] = APP
        check("restore-postgres-shape")
        self.runner.cluster_inventory[-1]["private_network_uuid"] = VPC
        self.runner.cluster_inventory[-1]["name"] = "rereply-staging-pg"
        check("restore-cluster-inventory")

    def test_restore_cli_requires_plan_and_refuses_extra_restore_flags_in_setup(self):
        with (mock.patch.object(setup.Path, "home", return_value=self.base),
              mock.patch.object(setup, "Runner") as runner, contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(setup.main(["restore-switch", "--restored-postgres-id", RESTORED]), 1)
            self.assertEqual(setup.main(["redeploy", "--plan"]), 1)
            for extra in (["--fork-har", "a.har"], ["--fork-har-sha256", "a" * 64],
                          ["--drill-started-at", "2026-11-27T12:00:00Z"], ["--proposed-stage-target", "target.json"]):
                self.assertEqual(setup.main(["restore-switch", "--plan", *extra]), 1)
            runner.assert_not_called()

    def prepare_fork_audit(self):
        self.prepare_restore()
        source, restored = self.runner.cluster_inventory[0], self.runner.cluster_inventory[-1]
        source["created_at"] = "2026-01-01T00:00:00Z"
        restored["created_at"] = "2026-11-27T12:00:10Z"
        api = "https://api.digitalocean.com/v2/databases"
        def entry(method, url, when, status, db):
            return {"startedDateTime": when, "request": {"url": url, "method": method},
                    "response": {"status": status, "content": {"mimeType": "application/json",
                                 "text": json.dumps({"database": {**db, "connection": {"password": SECRET}}})}}}
        get = entry("GET", api + "/" + PG, "2026-11-27T12:00:05.100Z", 200, source)
        post = entry("POST", api, "2026-11-27T12:00:10.200Z", 201, {**restored, "status": "forking"})
        request = {key: restored[key] for key in ("name", "engine", "version", "region", "private_network_uuid")}
        request["backup_restore"] = {"database_name": source["name"], "backup_created_at": "2026-11-27T11:00:00Z"}
        post["request"]["postData"] = {"mimeType": "application/json", "text": json.dumps(request)}
        return {"log": {"version": "1.2", "entries": [get, post]}}

    def audit_args(self, value):
        path = self.kit.state_path.parent / "fork.har"
        raw = json.dumps(value).encode()
        path.write_bytes(raw)
        path.chmod(0o600)
        return path, setup.hashlib.sha256(raw).hexdigest(), "2026-11-27T12:00:00Z"

    def proposed_restore_target(self):
        from test_stage_fixture import fixture
        canary = self.kit.state["canary"]
        completed = fixture()["canary"]
        for key in ("namespace", "fixture", "klinik_organization_id"):
            canary[key] = completed[key]
        canary["fixture"]["descriptor"]["product_origin"] = canary["origin"]
        self.kit.state["applied_canary_organization"] = canary["klinik_organization_id"]
        self.runner.spec = self.kit.build_spec()
        current = setup.stage_fixture.export_target(self.kit.state, self.kit.staging_pins,
                                                    self.kit.production, self.kit.template)
        proposed = dict(current, postgres_id=RESTORED, postgres_name="pitr-hour-one")
        path = self.kit.state_path.parent / "proposed-target.json"
        path.write_text(json.dumps(proposed))
        path.chmod(0o600)
        return path, current, proposed

    def test_restore_cli_binds_original_fork_and_secret_free_target_handoff(self):
        audit = self.prepare_fork_audit()
        path, pin, start = self.audit_args(audit)
        proposed_path, current, proposed = self.proposed_restore_target()
        before = self.kit.state_path.read_bytes()
        target, images = self.base / "target.json", self.base / "images.json"
        target.write_text(json.dumps(self.target))
        images.write_text(json.dumps(self.images))
        out = io.StringIO()
        with (mock.patch.object(setup.Path, "home", return_value=self.base),
              mock.patch.object(setup, "Setup", return_value=self.kit), contextlib.redirect_stdout(out)):
            self.assertEqual(setup.main(["restore-switch", "--plan", "--doctl-config", str(self.config),
                "--target", str(target), "--images", str(images), "--private-file", str(self.kit.state_path),
                "--restored-postgres-id", RESTORED, "--team-sha256", self.target["team_sha256"],
                "--fork-har", str(path), "--fork-har-sha256", pin, "--drill-started-at", start,
                "--proposed-stage-target", str(proposed_path)]), 0)
        plan = json.loads(out.getvalue())
        lineage = plan["pitr"]
        self.assertEqual(lineage["fork_har_sha256"], pin)
        self.assertEqual(lineage["recovery_point"], "2026-11-27T11:00:00Z")
        self.assertEqual(lineage["restored_created_at"], "2026-11-27T12:00:10Z")
        self.assertEqual(plan["handoff"]["postgres_id_sha256"], setup.digest(RESTORED))
        self.assertEqual(plan["handoff"]["retained_postgres_id_sha256"], setup.digest(PG))
        self.assertEqual(plan["handoff"]["valkey_id_sha256"], setup.digest(VK))
        self.assertTrue(plan["handoff"]["proposed_stage_target_verified"])
        self.assertEqual(plan["handoff"]["current_stage_target_sha256"], setup.ship_common.sha256_value(current))
        self.assertEqual(plan["handoff"]["proposed_stage_target_sha256"], setup.ship_common.sha256_value(proposed))
        self.assertNotIn("pitr-source-and-time-evidence", plan["outstanding"])
        self.assertIn("reviewed-stage-target-handoff", plan["outstanding"])
        self.assertFalse(plan["protected_stage_eligible"])
        for private in (PG, RESTORED, APP, VK, SECRET, str(path), "postgresql://", "private_network_uuid"):
            self.assertNotIn(private, out.getvalue())
        self.assertEqual(self.runner.writes, [])
        self.assertEqual(self.kit.state_path.read_bytes(), before)

    def test_restore_refuses_changed_owner_target_before_connection_reads(self):
        args = self.audit_args(self.prepare_fork_audit())
        path, _, proposed = self.proposed_restore_target()
        for change in ({"postgres_id": PG}, {"postgres_name": "other"}, {"vpc_id": APP},
                       {"template_values": {**proposed["template_values"], "canary_organization": APP}}):
            with self.subTest(field=next(iter(change))):
                path.write_text(json.dumps({**proposed, **change}))
                self.runner.calls.clear()
                with self.assertRaisesRegex(setup.Refused, "restore-proposed-stage-target"):
                    self.kit.restore_plan(self.target["team_sha256"], RESTORED,
                                          fork_audit=args, proposed_stage_target=path)
                self.assertFalse(any(a[:2] == ["databases", "connection"] for a in self.runner.calls))
                self.assertEqual(self.runner.writes, [])

    def restore_journal_fixture(self):
        import restore_switch
        audit = self.audit_args(self.prepare_fork_audit())
        target = self.proposed_restore_target()[0]
        setup.save_private(self.kit.state_path, self.kit.state)
        options = dict(fork_audit=audit, proposed_stage_target=target)
        review = self.kit.restore_plan(self.target["team_sha256"], RESTORED, **options)["review_sha256"]
        operation = restore_switch.Switch(self.kit, self.target["team_sha256"], RESTORED, review)
        return operation, options

    def test_restore_concurrent_attempt_reservation_has_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        import restore_switch
        op, _ = self.restore_journal_fixture()
        def claim(value):
            try:
                restore_switch.reserve(op.attempt, {"review": value}, "restore-attempt-consumed")
                return True
            except setup.Refused as err:
                self.assertEqual(str(err), "restore-attempt-consumed")
                return False
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(claim, ("first", "second")))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(op.read(op.attempt)["review"], ("first", "second")[results.index(True)])

    def test_restore_rereads_fork_identity_and_supports_encoded_response(self):
        audit = self.prepare_fork_audit()
        content = audit["log"]["entries"][1]["response"]["content"]
        content.update(text=setup.base64.b64encode(content["text"].encode()).decode(), encoding="base64")
        args = self.audit_args(audit)
        def plan():
            return self.kit.restore_plan(self.target["team_sha256"], RESTORED, fork_audit=args)
        self.assertFalse(plan()["handoff"]["proposed_stage_target_verified"])
        original = self.runner.do
        polls = 0
        def change_creation(config, *command, **kwargs):
            nonlocal polls
            value = original(config, *command, **kwargs)
            if command == ("databases", "list"):
                polls += 1
                if polls == 2:
                    next(row for row in value if row["id"] == RESTORED)["created_at"] = "2026-11-27T12:00:11Z"
            return value
        self.runner.do = change_creation
        with self.assertRaisesRegex(setup.Refused, "restore-audit-cluster"):
            plan()
        self.assertEqual(polls, 2)
        self.assertEqual(self.runner.writes, [])

    def test_restore_refuses_unbound_or_contradictory_fork_before_role_secrets(self):
        original = self.prepare_fork_audit()
        for case in ("pin", "omitted-time", "off-one-second", "source-name", "source-id", "response-id",
                     "response-created", "failed-post", "retried-post", "foreign-endpoint", "late-source",
                     "fractional-point", "stale-read", "malformed-offset"):
            with self.subTest(case=case):
                audit = copy.deepcopy(original)
                get, post = audit["log"]["entries"]
                body = json.loads(post["request"]["postData"]["text"])
                if case == "omitted-time": del body["backup_restore"]["backup_created_at"]
                if case == "off-one-second": body["backup_restore"]["backup_created_at"] = "2026-11-27T10:59:59Z"
                if case == "fractional-point": body["backup_restore"]["backup_created_at"] = "2026-11-27T11:00:00.000000001Z"
                if case == "malformed-offset": body["backup_restore"]["backup_created_at"] = "2026-11-27T12:00:00+00:60"
                if case == "source-name": body["backup_restore"]["database_name"] = "different-pg"
                post["request"]["postData"]["text"] = json.dumps(body)
                if case == "source-id": get["request"]["url"] = get["request"]["url"].replace(PG, VPC)
                if case == "late-source": get["startedDateTime"] = "2026-11-27T12:02:00Z"
                if case == "stale-read": get["startedDateTime"] = "2026-11-26T12:00:05Z"
                if case == "response-id": post["response"]["content"]["text"] = post["response"]["content"]["text"].replace(RESTORED, VPC)
                if case == "response-created": post["response"]["content"]["text"] = post["response"]["content"]["text"].replace("12:00:10", "12:00:15")
                if case == "failed-post": post["response"]["status"] = 422
                if case == "retried-post": audit["log"]["entries"].append(post)
                if case == "foreign-endpoint": post["request"]["url"] = "https://foreign.invalid/v2/databases"
                path, pin, start = self.audit_args(audit)
                self.runner.calls.clear()
                with self.assertRaisesRegex(setup.Refused, "restore-audit"):
                    self.kit.restore_plan(self.target["team_sha256"], RESTORED,
                                          fork_audit=(path, "0"*64 if case == "pin" else pin, start))
                self.assertFalse(any(a[:3] == ["databases", "user", "get"] for a in self.runner.calls))
                self.assertEqual(self.runner.writes, [])

    def test_restore_refuses_active_spec_or_deployment_change_without_writes(self):
        self.prepare_restore()
        original = self.runner.do
        for mode, error in (("private-drift", "restore-active-spec-drift"), ("second-poll", "restore-active-deployment"),
                            ("transition", "restore-app-transition"), ("bad-binding", "restore-source-template"),
                            ("unsafe-host", "database-connection"), ("wrong-role", "database-user"),
                            ("shared-endpoint", "restore-endpoint-alias")):
            with self.subTest(mode=mode):
                polls = 0
                def changed(config, *args, **kwargs):
                    nonlocal polls
                    result = copy.deepcopy(original(config, *args, **kwargs))
                    if args[:2] == ("apps", "get"):
                        polls += 1
                        if mode == "second-poll" and polls == 2:
                            result[0]["active_deployment"]["id"] = VPC
                        if mode == "transition": result[0]["pending_deployment"] = {"id": VPC}
                        if mode == "bad-binding": result[0]["spec"]["databases"][1]["db_user"] = "rereply_app"
                    if mode == "private-drift" and args[:2] == ("apps", "get-deployment"):
                        next(env for env in result[0]["spec"]["services"][0]["envs"] if env["type"] == "SECRET")["value"] = "changed"
                    if mode == "unsafe-host" and args == ("databases", "connection", RESTORED, "--private"):
                        result[0]["host"] = "fake.invalid/other?host=elsewhere"
                    if mode == "wrong-role" and args == ("databases", "user", "get", RESTORED, "rereply_app"):
                        result[0]["name"] = "doadmin"
                    if mode == "shared-endpoint" and args == ("databases", "connection", RESTORED, "--private"):
                        result[0]["host"] = "staging.invalid"
                    return result
                self.runner.do = changed
                before = self.kit.state_path.read_bytes()
                with self.assertRaisesRegex(setup.Refused, error):
                    self.kit.restore_plan(self.target["team_sha256"], RESTORED)
                self.assertEqual(self.runner.writes, [])
                self.assertEqual(before, self.kit.state_path.read_bytes())

    def test_missing_deployment_identity_stops_without_firewall_replacement(self):
        self.bootstrap()
        self.runner.deployment_response_missing = True
        with self.assertRaisesRegex(setup.Refused, "deployment-response-ambiguous"): self.kit.app()
        self.assertEqual(len(self.runner.writes), 1)
        self.assertEqual(self.kit.state["pending_operation"], "create-app")

    def test_failed_health_retains_operator_access_and_journal(self):
        self.bootstrap()
        self.runner.health_ok = False
        with self.assertRaisesRegex(setup.Refused, "health-failed"): self.kit.app()
        for rules in self.runner.rules.values():
            self.assertIn({"type": "ip_addr", "value": "198.51.100.8"}, rules)
            self.assertIn({"type": "app", "value": APP}, rules)
        self.assertEqual(self.kit.state["pending_operation"], "create-app")

    def test_redeploy_refuses_non_secret_environment_drift_before_write(self):
        self.bootstrap()
        self.kit.app()
        self.runner.writes.clear()
        self.runner.spec["services"][0]["envs"][0]["value"] = "production"
        with self.assertRaisesRegex(setup.Refused, "non-secret-env-drift"): self.kit.app(True)
        self.assertEqual(self.runner.writes, [])

    def test_record_and_template_keep_images_and_owner_credential_scoped(self):
        self.bootstrap()
        spec = self.kit.build_spec()
        for service in spec["services"]:
            self.assertNotIn("WHATOMATE_DATABASE__MIGRATION_URL", {e["key"] for e in service["envs"]})
            self.assertNotIn("registry_credentials", service["image"])
            self.assertFalse(service["image"]["deploy_on_push"]["enabled"])
            self.assertEqual(service["image"]["registry"], "ghcr.io")
            self.assertTrue(service["image"]["repository"].startswith("medtechcorps-netizen/rereply-"))
        self.assertEqual(spec["jobs"][0]["run_command"], "./rereply rls-migrate -config config.toml")
        self.assertEqual(spec["jobs"][0]["kind"], "PRE_DEPLOY")
        self.assertNotIn("domains", spec)

    def test_redeploy_enables_only_provisioned_organization(self):
        self.bootstrap()
        self.kit.app()
        self.kit.state["canary"]["klinik_organization_id"] = ORG
        # Simulate a newly issued deployment for the update.
        old_do = self.runner.do
        def with_old_deployment(config, *args, **kwargs):
            value = old_do(config, *args, **kwargs)
            if args[:2] == ("apps", "get") and len(self.runner.writes) == 5:
                value[0]["active_deployment"]["id"] = "77777777-7777-4777-8777-777777777777"
            if args[:2] == ("apps", "get-deployment"):
                value[0]["id"] = args[3]
            return value
        self.runner.do = with_old_deployment
        self.kit.app(True)
        self.assertEqual(self.kit.state["applied_canary_organization"], ORG)

    def test_pending_operation_is_never_retried(self):
        self.bootstrap()
        self.kit.checkpoint("create-app")
        with self.assertRaisesRegex(setup.Refused, "operation-needs-reconciliation"): self.kit.preflight()
        self.assertEqual(self.runner.writes, [])

    def test_private_state_cannot_live_in_another_checkout(self):
        other = self.base / "another-checkout"
        other.mkdir()
        (other / ".git").write_text("gitdir: synthetic\n")
        with self.assertRaisesRegex(setup.Refused, "private-path-in-checkout"):
            setup.private_path(other / "rereply-staging" / "state.json")

    def test_subprocess_failures_do_not_echo_private_output(self):
        runner = setup.Runner()
        completed = setup.subprocess.CompletedProcess([], 1, SECRET.encode(), SECRET.encode())
        with mock.patch.object(setup.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(setup.Refused, "command-failed-or-ambiguous") as caught:
                runner.run(["doctl", "anything"])
        self.assertNotIn(SECRET, str(caught.exception))

    def test_successful_app_and_redeploy_print_hashes_without_private_identifiers(self):
        target = self.base / "target.json"
        images = self.base / "images.json"
        target.write_text(json.dumps(self.target))
        images.write_text(json.dumps(self.images))
        completed = mock.Mock(target=self.target, state={
            "app_id": APP, "deployment_id": DEPLOY, "secret": SECRET,
            "origin_sha256": setup.digest("https://synthetic.ondigitalocean.app"),
        })
        for command in ("app", "redeploy"):
            with self.subTest(command=command):
                stdout, stderr = io.StringIO(), io.StringIO()
                with mock.patch.object(Path, "home", return_value=self.base), mock.patch.object(setup, "Setup", return_value=completed), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    result = setup.main([command, "--target", str(target), "--images", str(images),
                                         "--private-file", str(self.kit.state_path), "--doctl-config", str(self.config)])
                self.assertEqual(result, 0)
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(stdout.getvalue().splitlines(), [
                    "staging-setup: complete", "team_sha256=" + self.target["team_sha256"],
                    "app_id_sha256=" + setup.digest(APP), "origin_sha256=" + completed.state["origin_sha256"],
                ])
                for private in (APP, DEPLOY, PG, VK, VPC, SECRET):
                    self.assertNotIn(private, stdout.getvalue() + stderr.getvalue())

    def test_invalid_completed_app_identity_is_refused_before_success_output(self):
        target = self.base / "target.json"
        images = self.base / "images.json"
        target.write_text(json.dumps(self.target))
        images.write_text(json.dumps(self.images))
        completed = mock.Mock(target=self.target, state={"app_id": SECRET})
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(Path, "home", return_value=self.base), mock.patch.object(setup, "Setup", return_value=completed), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = setup.main(["app", "--target", str(target), "--images", str(images),
                                 "--private-file", str(self.kit.state_path), "--doctl-config", str(self.config)])
        self.assertEqual(result, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("completed-app-identity", stderr.getvalue())
        self.assertNotIn(SECRET, stderr.getvalue())

    def test_predeploy_success_must_name_the_migration_job(self):
        self.bootstrap()
        original = self.runner.do
        def bad(config, *args, **kwargs):
            result = original(config, *args, **kwargs)
            if args[:2] == ("apps", "get-deployment"):
                result[0]["jobs"] = [{"name": "other", "phase": "SUCCEEDED"}]
            return result
        self.runner.do = bad
        with self.assertRaises(setup.do_app.PostDeployGuard): self.kit.app()
        self.assertTrue(self.kit.state.get("pending_operation"))

    def test_provider_default_omission_and_secret_ciphertext_are_accepted(self):
        self.bootstrap()
        expected = self.kit.build_spec()
        actual = copy.deepcopy(expected)
        for rule in actual["ingress"]["rules"]:
            rule["component"].pop("preserve_path_prefix", None)
        for component in actual["services"] + actual["jobs"]:
            component["image"].pop("deploy_on_push")
            for env in component["envs"]:
                if env["type"] == "SECRET": env["value"] = "EV[1:synthetic-ciphertext]"
                if env["type"] == "GENERAL": env.pop("type")
                env.pop("scope")
        actual["services"].reverse()
        actual["databases"].reverse()
        self.kit.verify_spec(actual, expected)

    def test_template_uses_default_lan_routes_without_duplicate_listener_ports(self):
        self.bootstrap()
        spec = self.kit.build_spec()
        services = {item["name"]: item for item in spec["services"]}
        self.assertEqual({name: item["http_port"] for name, item in services.items()},
                         {"omnitech-web": 8080, "meta-relay": 8081, "gmail-relay": 8082, "graph-stub": 8090})
        for item in services.values():
            self.assertEqual(item["internal_ports"], [])
            self.assertNotIn(item["http_port"], item["internal_ports"])
        envs = {item["name"]: {env["key"]: env["value"] for env in item["envs"]}
                for item in spec["services"] + spec["jobs"]}
        for name in ("omnitech-web", "rereply-rls-migrate"):
            self.assertEqual(envs[name]["WHATOMATE_WHATSAPP__BASE_URL"], "http://graph-stub")
        for key in ("META_RELAY_FACEBOOK_GRAPH_BASE_URL", "META_RELAY_INSTAGRAM_GRAPH_BASE_URL"):
            self.assertEqual(envs["meta-relay"][key], "http://graph-stub")
        self.assertEqual(envs["graph-stub"]["STUB_CALLBACK_ORIGIN"], "http://omnitech-web")
        for name, key, listen in (("meta-relay", "META_RELAY_LISTEN_ADDR", ":8081"),
                                  ("gmail-relay", "GMAIL_RELAY_LISTEN_ADDR", ":8082"),
                                  ("graph-stub", "STUB_LISTEN_ADDR", ":8090")):
            self.assertEqual(envs[name][key], listen)
        self.assertEqual([rule for rule in spec["ingress"]["rules"] if rule["component"]["name"] == "graph-stub"],
                         [{"match": {"path": {"prefix": "/_stub/_control"}},
                           "component": {"name": "graph-stub", "rewrite": "/_control/"}}])
        control = next(env for env in services["graph-stub"]["envs"] if env["key"] == "STUB_CONTROL_KEY")
        self.assertEqual(control["type"], "SECRET")
        self.kit.verify_spec(spec, spec)

    def test_absent_additional_ports_complete_app_verification(self):
        self.bootstrap()
        original = self.runner.do
        def readback(config, *args, **kwargs):
            result = original(config, *args, **kwargs)
            if args[:2] in (("apps", "get"), ("apps", "get-deployment")):
                result = copy.deepcopy(result)
                for component in result[0]["spec"]["services"]:
                    del component["internal_ports"]
            return result
        self.runner.do = readback
        self.kit.app()
        self.assertFalse(self.kit.state.get("pending_operation"))
        self.assertTrue(self.kit.state.get("origin_sha256"))
        for rules in self.runner.rules.values():
            self.assertEqual(rules, [{"type": "app", "value": APP}])

    def test_nonempty_or_malformed_additional_ports_are_refused(self):
        self.bootstrap()
        expected = self.kit.build_spec()
        for index, service in enumerate(expected["services"]):
            for value in (None, False, 0, "", "[]", {}, [service["http_port"]], [9999]):
                actual = copy.deepcopy(expected)
                actual["services"][index]["internal_ports"] = value
                with self.subTest(service=service["name"], value=value), self.assertRaisesRegex(setup.Refused, "staging-service-drift"):
                    self.kit.verify_spec(actual, expected)
            # A template regression must not turn a duplicated main listener
            # into an accepted topology merely by copying it into expected.
            duplicate = copy.deepcopy(expected)
            duplicate["services"][index]["internal_ports"] = [service["http_port"]]
            with self.assertRaisesRegex(setup.Refused, "staging-service-drift"):
                self.kit.verify_spec(duplicate, duplicate)

    def test_adversarial_provider_topology_is_refused(self):
        self.bootstrap()
        expected = self.kit.build_spec()
        mutations = {
            "product-digest": lambda s: s["services"][0]["image"].update(digest="sha256:" + "e" * 64),
            "stub-repository": lambda s: s["services"][3]["image"].update(repository="other/stub"),
            "image-tag": lambda s: s["services"][0]["image"].update(tag="latest"),
            "auto-deploy": lambda s: s["services"][0]["image"].update(deploy_on_push={"enabled": True}),
            "registry-credential": lambda s: s["services"][0]["image"].update(registry_credentials=SECRET),
            "git-source": lambda s: s["services"][0].update(github={"repo": "other/source"}),
            "control-route": lambda s: s["ingress"]["rules"][0]["match"]["path"].update(prefix="/_stub"),
            "control-rewrite": lambda s: s["ingress"]["rules"][0]["component"].update(rewrite="/"),
            "redirect": lambda s: s["ingress"]["rules"][0].update(redirect={"authority": "other.invalid"}),
            "db-owner": lambda s: s["databases"][0].update(db_user="doadmin"),
            "db-cluster": lambda s: s["databases"][0].update(cluster_name="other-cluster"),
            "extra-service": lambda s: s["services"].append(dict(s["services"][0], name="extra")),
            "duplicate-service": lambda s: s["services"].append(copy.deepcopy(s["services"][0])),
            "duplicate-job": lambda s: s["jobs"].append(copy.deepcopy(s["jobs"][0])),
            "swapped-component-group": lambda s: s["jobs"].append(s["services"].pop(0)),
            "job-command": lambda s: s["jobs"][0].update(run_command="./rereply server"),
            "job-kind": lambda s: s["jobs"][0].update(kind="POST_DEPLOY"),
            "service-command": lambda s: s["services"][0].update(run_command="sleep infinity"),
            "health-path": lambda s: s["services"][0]["health_check"].update(http_path="/"),
            "internal-port": lambda s: s["services"][0].update(internal_ports=[9999]),
            "size": lambda s: s["services"][0].update(instance_count=2),
            "autoscale": lambda s: s["services"][0].update(autoscaling={"max_instance_count": 5}),
            "log-sink": lambda s: s["services"][0].update(log_destinations=[{"name": "external"}]),
            "domain": lambda s: s.update(domains=[{"domain": "other.invalid"}]),
            "app-env": lambda s: s.update(envs=[{"key": "WHATOMATE_APP__ENVIRONMENT", "value": "production"}]),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                actual = copy.deepcopy(expected)
                mutate(actual)
                with self.assertRaises(setup.Refused): self.kit.verify_spec(actual, expected)

    def test_doctl_omitted_empty_general_values_complete_app_verification(self):
        self.bootstrap()
        original = self.runner.do
        omitted = []
        def readback(config, *args, **kwargs):
            result = original(config, *args, **kwargs)
            if args[:2] in (("apps", "get"), ("apps", "get-deployment")):
                result = copy.deepcopy(result)
                for component in result[0]["spec"]["services"] + result[0]["spec"]["jobs"]:
                    # godo serializes an explicit false as an empty object too.
                    component["image"]["deploy_on_push"] = {}
                    for env in component["envs"]:
                        if env["type"] == "GENERAL" and env["value"] == "":
                            del env["value"]
                            omitted.append((component["name"], env["key"]))
                            if component["name"] == "rereply-rls-migrate": del env["type"]
                        elif env["type"] == "SECRET":
                            env["value"] = "EV[1:synthetic-ciphertext]"
            return result
        self.runner.do = readback
        self.kit.app()
        self.assertTrue(any(name == "omnitech-web" for name, _ in omitted))
        self.assertTrue(any(name == "rereply-rls-migrate" for name, _ in omitted))
        self.assertTrue(self.kit.state.get("origin_sha256"))
        for rules in self.runner.rules.values():
            self.assertEqual(rules, [{"type": "app", "value": APP}])

    def test_empty_general_equivalence_rejects_null_wrong_type_and_missing_nonempty(self):
        self.bootstrap()
        expected = self.kit.build_spec()
        for group in ("services", "jobs"):
            for omit_type in (False, True):
                for value in (None, False, 0, [], {}, "different"):
                    actual = copy.deepcopy(expected)
                    env = next(item for item in actual[group][0]["envs"] if item["type"] == "GENERAL" and item["value"] == "")
                    env["value"] = value
                    if omit_type: del env["type"]
                    with self.subTest(group=group, omit_type=omit_type, value=value), self.assertRaisesRegex(setup.Refused, "non-secret-env-drift"):
                        self.kit.verify_spec(actual, expected)
                actual = copy.deepcopy(expected)
                env = next(item for item in actual[group][0]["envs"] if item["type"] == "GENERAL" and item["value"])
                del env["value"]
                if omit_type: del env["type"]
                with self.subTest(group=group, missing_nonempty=True, omit_type=omit_type), self.assertRaisesRegex(setup.Refused, "non-secret-env-drift"):
                    self.kit.verify_spec(actual, expected)

    def test_active_deployment_drift_retains_operator_access(self):
        self.bootstrap()
        original = self.runner.do
        def drift(config, *args, **kwargs):
            result = original(config, *args, **kwargs)
            if args[:2] == ("apps", "get-deployment"):
                result = copy.deepcopy(result)
                result[0]["spec"]["services"][3]["image"]["digest"] = "sha256:" + "e" * 64
            return result
        self.runner.do = drift
        with self.assertRaisesRegex(setup.Refused, "staging-image-drift"): self.kit.app()
        for rules in self.runner.rules.values():
            self.assertIn({"type": "ip_addr", "value": "198.51.100.8"}, rules)
        self.assertEqual(len(self.runner.writes), 3)

    def test_redeploy_checks_actual_deployment_before_writing(self):
        self.bootstrap()
        self.kit.app()
        self.runner.writes.clear()
        original = self.runner.do
        def drift(config, *args, **kwargs):
            result = original(config, *args, **kwargs)
            if args[:2] == ("apps", "get-deployment"):
                result = copy.deepcopy(result)
                result[0]["spec"]["databases"][0]["cluster_name"] = "other"
            return result
        self.runner.do = drift
        with self.assertRaisesRegex(setup.Refused, "staging-database-drift"): self.kit.app(True)
        self.assertEqual(self.runner.writes, [])


# Representative output of doctl auth init/switch v1.164: all command defaults
# coexist with a root `context` selector. Every value here is synthetic.
DOCTL_DEFAULTS = """1-click:
  list:
    type: ""
access-token: ""
api-url: ""
apps:
  create:
    spec: ""
    wait: false
  logs:
    follow: false
auth:
  init:
    token-validation-server: https://cloud.digitalocean.com
auth-contexts:
    default: "true"
    rereply-staging: synthetic-staging-token
compute:
  droplet:
    create:
      enable-monitoring: false
      image: ""
context: rereply-staging
databases:
  connection:
    private: false
    user: doadmin
http-retry-max: 5
interactive: false
output: text
trace: false
verbose: false
"""


class RestoreProductionPinTests(test_ship_production.ProductionCase):
    def test_restore_dry_run_requires_both_new_target_pins_and_both_app_bindings(self) -> None:
        restored_id = "aaaaaaaa-2929-4aaa-8aaa-aaaaaaaaaaaa"
        restored_name = "synthetic-restored-production"
        fake = self.h.do
        original_get = fake._get
        def get(path, url):
            prefix = "/v2/databases/" + restored_id
            if path == prefix:
                cluster = dict(fake.database, id=restored_id, name=restored_name)
                return support.FakeResponse(json.dumps({"database":cluster}).encode(),url)
            if path == prefix + "/backups?page=1&per_page=200":
                body = {"backups":fake.backups,"links":{},"meta":{"total":len(fake.backups)}}
                return support.FakeResponse(json.dumps(body).encode(),url)
            return original_get(path,url)
        for binding in fake.spec["databases"]:
            if binding["engine"] == "PG":
                binding["cluster_name"] = restored_name
        def run(secret_id, reviewed_name):
            self.h.production_env("dry-run")
            secret = json.loads(self.h.env["SHIP_TARGET_JSON"])
            secret["postgres_cluster_id"] = secret_id
            self.h.env["SHIP_TARGET_JSON"] = json.dumps(secret)
            public = support.make_target()
            public["postgres"]["cluster_name_sha256"] = setup.ship_common.sha256_text(reviewed_name)
            self.h.paths["target"].write_bytes(setup.ship_common.canonical_file_bytes(public))
            fake.deployments[fake.active]["spec"] = copy.deepcopy(fake.spec)
            return self.h.run("production")
        with mock.patch.object(fake,"_get",side_effect=get):
            for secret_id, name in ((support.PG_ID,restored_name),(restored_id,support.CLUSTER_NAME)):
                with self.subTest(secret_id=secret_id, reviewed=name):
                    self.assertNotEqual(run(secret_id,name),ship.EXIT_OK)
            self.assertEqual(run(restored_id,restored_name),ship.EXIT_OK)
            self.assertIn(("GET","/v2/databases/" + restored_id + "/backups?page=1&per_page=200"),fake.requests)
            fake.spec["databases"][0]["cluster_name"] = support.CLUSTER_NAME
            self.assertNotEqual(run(restored_id,restored_name),ship.EXIT_OK)
        self.assertEqual(fake.put_count(),0)


class RestoreWorkflowTests(unittest.TestCase):
    def test_restore_uses_only_the_existing_protected_staging_jobs(self):
        inputs = workflow.DOC["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"mode", "drill", "target_release"})
        for job, operation in (("deploy-staging", "deploy"), ("staging-rollback", "rollback")):
            stage_steps = [step for step in workflow.JOBS[job]["steps"] if "STAGING_TARGET_JSON" in step.get("env", {})]
            self.assertEqual(len(stage_steps), 1)
            self.assertEqual(stage_steps[0]["run"], "/usr/bin/python3 -I -S -B release/deployment/stage.py " + operation)
            self.assertEqual(stage_steps[0]["env"]["STAGING_TARGET_JSON"], "${{ secrets.STAGING_TARGET_JSON }}")
            self.assertEqual(workflow.JOBS[job]["concurrency"], {"group": "ship-staging", "cancel-in-progress": False})
        self.assertNotIn("stage-restore", workflow.SOURCE)

    def test_restored_stage_keeps_ordinary_crm_and_rollback_conditions(self):
        results = {name: "success" for name in workflow.JOBS}
        self.assertTrue(workflow.condition("e2e-staging", "stage", results=results))
        self.assertFalse(workflow.condition("production", "stage", results=results))
        self.assertFalse(workflow.condition("staging-rollback", "stage", results=results))
        self.assertTrue(workflow.condition("staging-rollback", "stage", results={**results, "e2e-staging": "failure"}))


class RestoreCloseoutTests(unittest.TestCase):
    def setUp(self):
        import restore_switch
        from test_restore_handoff import HandoffTests

        prior = HandoffTests()
        prior.setUp()
        self.addCleanup(prior.doCleanups)
        self.switch, self.kit, self.runner = prior.switch, prior.kit, prior.f.runner
        self.signatures = prior.signatures
        plan = self.kit.restore_plan(prior.case.team, RESTORED, owner_components=True, **prior.case.options)
        handoff, _ = self.switch._component_material(None, None, plan["component_command_proposal_sha256"],
                                                    **prior.case.options)
        attempt = {"review_sha256": self.switch.review, "component_handoff": handoff,
                   "owner_preflight_receipt_sha256": setup.ship_common.sha256_value(handoff["preflight"])}
        ack = {"review_sha256": self.switch.review, "accepted_spec": handoff["proposal"]["submitted_spec_sha256"],
               "deployment_sha256": setup.digest("88888888-8888-4888-8888-888888888888")}
        restore_switch.submission.reserve(self.switch.attempt, attempt)
        restore_switch.submission.reserve(self.switch.ack, ack)
        self.kit.checkpoint(self.switch.marker)
        self.original = self.switch.read(self.kit.state_path)
        self.archive = self.switch.journal.with_name(self.switch.journal.stem + "-closed.json")
        self.full_inventory = copy.deepcopy(self.runner.cluster_inventory)
        self.runner.cluster_inventory = [r for r in self.full_inventory if r["id"] != RESTORED]
        self.owner = self.enterContext(mock.patch.object(restore_switch, "require_owner_login"))
        self.idle = self.enterContext(mock.patch.object(self.runner, "release_idle", create=True))
        self.health = self.enterContext(mock.patch.object(self.runner, "health", create=True))

    def close(self):
        return self.switch.close_original(maintenance_window=True)

    def test_owner_cli_closes_the_consumed_slot_and_restores_the_ordinary_target_export(self):
        attempt = self.switch.read(self.switch.attempt)
        self.assertEqual(list(self.kit.state_path.parent.glob("restore-switch-*-contact-*.json")), [])
        folder = self.kit.state_path.parent
        target, images = folder / "close-target.json", folder / "close-images.json"
        target.write_bytes(setup.ship_common.canonical_file_bytes(self.kit.target))
        images.write_bytes(setup.ship_common.canonical_file_bytes(self.kit.images))
        stdout = io.StringIO()
        with (mock.patch.object(Path, "home", return_value=folder.parent), mock.patch.object(setup, "Setup", return_value=self.kit),
              contextlib.redirect_stdout(stdout)):
            code = setup.main(["restore-switch", "--close-original-reviewed", self.switch.review, "--exclusive-maintenance-window",
                               "--doctl-config", str(self.kit.config), "--private-file", str(self.kit.state_path),
                               "--team-sha256", self.switch.team, "--restored-postgres-id", RESTORED,
                               "--target", str(target), "--images", str(images)])
        self.assertEqual(code, 0)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["status"], "closed-on-original-target")
        self.assertEqual(result["verified_final_postgres_id_sha256"], setup.digest(PG))
        self.assertFalse(result["drill_complete"])
        self.owner.assert_called_once_with(self.runner)
        self.health.assert_called_once_with(self.kit.state["canary"]["origin"])
        self.assertEqual(self.idle.call_count, 2)
        self.assertNotIn("pending_operation", self.switch.read(self.kit.state_path))
        self.assertFalse(self.switch.attempt.exists())
        self.assertEqual(self.switch.read(self.archive)["attempt"], attempt)
        self.assertTrue(self.switch.ack.exists() and self.switch.journal.exists())
        self.assertEqual(self.close(), result)
        self.assertEqual(self.kit.preflight(), SOURCE)
        ordinary = setup.stage_fixture.export_target(self.kit.state, self.kit.staging_pins, self.kit.production, self.kit.template)
        self.assertEqual(result["ordinary_target_sha256"], setup.ship_common.sha256_value(ordinary))
        self.assertEqual(self.runner.writes, [])

    def test_third_cluster_wrong_private_slot_busy_window_and_state_drift_stay_pending(self):
        with mock.patch.object(self.runner, "cluster_inventory", self.full_inventory):
            with self.assertRaises(setup.ship_common.ReleaseError):
                self.close()
        with self.assertRaisesRegex(setup.Refused, "restore-exclusive-maintenance-window"):
            self.switch.close_original()
        changed = copy.deepcopy(self.runner.spec)
        field = next(e for row in changed["services"] if row["name"] == "omnitech-web" for e in row["envs"]
                     if e["key"] == "WHATOMATE_DATABASE__URL")
        field["value"] = "EV[1:other-database]"
        with mock.patch.object(self.runner, "spec", changed), self.assertRaisesRegex(setup.Refused, "restore-close-original-spec"):
            self.close()
        with mock.patch.object(self.runner, "release_idle", side_effect=setup.Refused("release-active")), self.assertRaises(setup.Refused):
            self.close()
        self.assertEqual(self.switch.read(self.kit.state_path), self.original)
        self.assertTrue(self.switch.attempt.exists())
        self.assertFalse(self.archive.exists())
        self.assertEqual(self.runner.writes, [])

    def test_new_product_digests_require_real_signature_adapter_and_preserve_source_slots(self):
        from test_stage import NEW
        provider = self.runner.do
        self.runner.spec = setup.stage_contract.set_images(self.runner.spec, NEW)
        def completed(config, *args, **kwargs):
            value = provider(config, *args, **kwargs)
            if args[:2] == ("apps", "get-deployment"):
                value[0]["jobs"][0]["source_image_digest"] = NEW["web"]
            return value
        with mock.patch.object(self.runner, "do", side_effect=completed):
            self.signatures.side_effect = setup.ship_common.ReleaseError("attestation-unverified:stage-product")
            with self.assertRaises(setup.ship_common.ReleaseError):
                self.close()
            self.assertFalse(self.archive.exists())
            self.signatures.side_effect = None
            self.assertEqual(self.close()["status"], "closed-on-original-target")
        self.assertEqual(self.signatures.call_args.args[1:3], (NEW, SOURCE))
        self.assertEqual(self.runner.writes, [])

    def test_interruption_before_or_after_canonical_publish_resumes_without_replacing_another_attempt(self):
        with mock.patch.object(setup, "save_private", side_effect=OSError("stopped")), self.assertRaises(OSError):
            self.close()
        first_archive = self.archive.read_bytes()
        self.assertEqual(self.switch.read(self.kit.state_path), self.original)
        save = setup.save_private
        def stop_after_publish(path, value):
            save(path, value)
            raise OSError("stopped after publish")
        with mock.patch.object(setup, "save_private", side_effect=stop_after_publish), self.assertRaises(OSError):
            self.close()
        self.assertEqual(self.archive.read_bytes(), first_archive)
        self.kit.state = self.switch.read(self.kit.state_path)
        self.assertNotIn("pending_operation", self.kit.state)
        old = self.switch.attempt.read_bytes()
        self.switch.attempt.write_bytes(setup.ship_common.canonical_file_bytes({"review_sha256": "b" * 64}))
        with self.assertRaisesRegex(setup.Refused, "restore-attempt-different"):
            self.close()
        self.assertTrue(self.switch.attempt.exists())
        self.switch.attempt.write_bytes(old)
        with mock.patch.object(self.runner, "cluster_inventory", self.full_inventory), self.assertRaises(setup.ship_common.ReleaseError):
            self.close()
        self.assertTrue(self.switch.attempt.exists())
        self.assertEqual(self.close()["status"], "closed-on-original-target")
        self.assertFalse(self.switch.attempt.exists())
        self.assertEqual(self.archive.read_bytes(), first_archive)
        self.assertEqual(self.runner.writes, [])


class RestoreRunbookTests(unittest.TestCase):

    def test_owner_cli_reports_lost_provider_response_without_export_or_resubmission(self):
        import restore_switch
        from test_restore_handoff import HandoffTests

        fixture = HandoffTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        kit, runner, switch = fixture.kit, fixture.f.runner, fixture.switch
        folder = fixture.case.folder
        target, images, output = (folder / name for name in ("target.json", "images.json", "output.json"))
        target.write_text(json.dumps(kit.target))
        images.write_text(json.dumps(kit.images))
        base = ["restore-switch", "--team-sha256", fixture.case.team, "--restored-postgres-id", RESTORED,
                "--target", str(target), "--images", str(images), "--private-file", str(kit.state_path),
                "--doctl-config", str(kit.config)]
        audit, pin, start = fixture.case.options["fork_audit"]
        plan = kit.restore_plan(fixture.case.team, RESTORED, owner_components=True, **fixture.case.options)
        submit = [*base, "--submit-reviewed", switch.review, "--exclusive-maintenance-window",
                  "--component-proposal-sha256", plan["component_command_proposal_sha256"],
                  "--fork-har", str(audit), "--fork-har-sha256", pin, "--drill-started-at", start,
                  "--proposed-stage-target", str(fixture.case.options["proposed_stage_target"])]
        original = runner.do
        writes = []
        def lost(config, *args, **kwargs):
            if args[:2] == ("apps", "update"):
                writes.append(args[:2])
                raise TimeoutError()
            return original(config, *args, **kwargs)
        with (mock.patch.object(Path, "home", return_value=folder.parent),
              mock.patch.object(setup, "Setup", return_value=kit), mock.patch.object(runner, "do", side_effect=lost),
              mock.patch.object(restore_switch, "require_owner_login"), mock.patch.object(runner, "release_idle", create=True),
              contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err):
            self.assertEqual(setup.main(submit), 2)
            self.assertEqual(json.loads(out.getvalue())["status"], "outcome-unknown-reconcile")
            out.seek(0)
            out.truncate()
            kit.state = setup.object_json(kit.state_path.read_bytes())
            self.assertEqual(setup.main([*base, "--reconcile-reviewed", switch.review, "--write-stage-target", str(output)]), 1)
            self.assertEqual(json.loads(out.getvalue()), switch.report("source-still-active-outcome-unknown"))
            self.assertIn("restore-target-not-acknowledged", err.getvalue())
            self.assertFalse(output.exists() or switch.ack.exists())
            self.assertTrue(switch.attempt.exists())
            self.assertEqual(setup.main(submit), 1)
            self.assertIn("restore-attempt-consumed", err.getvalue())
            self.assertEqual(writes, [("apps", "update")])

    def test_owner_setup_plans_submits_once_and_exports_acknowledged_ordinary_target(self):
        import restore_switch
        from test_restore_component_overlay import ComponentOverlayTests
        from test_restore_stage_transition import RestoreStageTests, archived

        fixture = ComponentOverlayTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        kit, runner, folder = fixture.kit, fixture.f.runner, fixture.folder
        target, images, exported = (folder / name for name in ("owner-target.json", "owner-images.json", "stage-envelope.json"))
        target.write_bytes(setup.ship_common.canonical_file_bytes(kit.target))
        images.write_bytes(setup.ship_common.canonical_file_bytes(kit.images))
        setup.save_private(kit.state_path, kit.state)
        audit, audit_pin, start = fixture.options["fork_audit"]
        inputs = ["--fork-har", str(audit), "--fork-har-sha256", audit_pin, "--drill-started-at", start,
                  "--proposed-stage-target", str(fixture.options["proposed_stage_target"])]
        base = ["restore-switch", "--doctl-config", str(kit.config), "--private-file", str(kit.state_path),
                "--target", str(target), "--images", str(images), "--team-sha256", fixture.team, "--restored-postgres-id", RESTORED]
        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = setup.main([*base, *args])
            self.assertNotIn(SECRET, out.getvalue() + err.getvalue())
            return code, json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

        original_spec = copy.deepcopy(runner.spec)
        provider, commands = runner.do, runner.run
        deployment = archived.NEW
        accepted, active = [], False
        actor = {"type": "User", "login": setup.ship_common.APPROVER_LOGIN, "id": 23}
        repository = {"id": restore_switch.record_transport.REPOSITORY_ID,
                      "full_name": setup.REPOSITORY, "owner": dict(actor)}
        def gh(argv, **kwargs):
            if argv[:4] == ["gh", "api", "--hostname", "github.com"]:
                self.assertIn(argv[-1], ("user", "repos/" + setup.REPOSITORY))
                return json.dumps(actor if argv[-1] == "user" else repository).encode()
            return commands(argv, **kwargs)
        def do(config, *args, **kwargs):
            if args[:2] == ("apps", "update"):
                self.assertEqual((config, args), (kit.config, ("apps", "update", APP, "--spec", "-")))
                self.assertTrue((folder / "reset.lock").exists())
                submitted = json.loads(kwargs["input"])
                self.assertEqual(submitted, fixture.submitted)
                for component in submitted["services"] + submitted["jobs"]:
                    for env in component["envs"]:
                        if (component["name"], env["key"]) in setup.stage_restore_overlay.RESTORE_ROLES:
                            env["value"] = "EV[1:fixture]"
                accepted.append(submitted)
                return [{"id": APP, "spec": submitted, "pending_deployment": {"id": deployment}}]
            rows = provider(config, *args, **kwargs)
            if active and args[:2] == ("apps", "get"):
                rows[0]["active_deployment"]["id"] = deployment
            if active and args[:2] == ("apps", "get-deployment"):
                rows[0]["id"] = deployment
            return rows
        with (mock.patch.object(Path, "home", return_value=folder.parent),
              mock.patch.object(setup, "Setup", return_value=kit), mock.patch.object(runner, "run", side_effect=gh),
              mock.patch.object(runner, "do", side_effect=do), mock.patch.object(runner, "release_idle", create=True),
              mock.patch.object(restore_switch.stage_adapters, "verify_product_signatures") as signatures):
            code, plan = run("--plan", "--owner-components", *inputs)
            self.assertEqual(code, 0, plan)
            review = plan["review_sha256"]
            proposal = plan["component_command_proposal_sha256"]
            self.assertEqual(run("--prepare-reviewed", review, *inputs)[0], 0)
            submit = ["--submit-reviewed", review, "--exclusive-maintenance-window", "--component-proposal-sha256"]
            self.assertEqual(run(*submit, "0" * 64, *inputs)[0], 1)
            with mock.patch.dict(actor, id=24):
                self.assertEqual(run(*submit, proposal, *inputs)[0], 1)
            self.assertEqual(accepted, [])
            code, report = run(*submit, proposal, *inputs)
            self.assertEqual((code, report["status"]), (0, "response-recorded"))
            self.assertEqual(signatures.call_args.args[1:3], (fixture.plan["images"], SOURCE))
            self.assertEqual(run(*submit, proposal, *inputs)[0], 1)
            export = ["--reconcile-reviewed", review, "--write-stage-target", str(exported)]
            code, pending = run(*export)
            self.assertEqual(code, 1)
            self.assertEqual(pending["status"], "component-response-recorded-source-still-active")
            self.assertNotIn("private_stage_target_written", pending)
            self.assertFalse(exported.exists())
            self.assertNotIn("required_final_postgres_id_sha256", pending)
            self.assertFalse(pending["drill_complete"])
            # The ordinary plan identifies the original database even if the encrypted switch never becomes active.
            journal_path = folder / ("restore-switch-" + review + ".json")
            journal = setup.object_json(journal_path.read_bytes())
            self.assertEqual(setup.ship_common.sha256_value(journal), review)
            self.assertEqual(plan["source_postgres_id_sha256"], setup.digest(PG))
            self.assertEqual(journal["plan"]["source_postgres_id_sha256"], plan["source_postgres_id_sha256"])
            self.assertEqual(journal["plan"]["restored_postgres_id_sha256"], setup.digest(RESTORED))
            changed = copy.deepcopy(journal)
            changed["plan"]["source_postgres_id_sha256"] = setup.digest(RESTORED)
            setup.save_private(journal_path, changed)
            self.assertEqual(run(*export), (1, "staging-setup: refused: restore-journal-drift\n"))
            setup.save_private(journal_path, journal)
            with mock.patch.object(runner, "cluster_inventory", [row for row in runner.cluster_inventory if row["id"] != RESTORED]):
                code, reason = run("--close-original-reviewed", review, "--exclusive-maintenance-window")
            self.assertEqual((code, reason), (1, "staging-setup: refused: restore-close-stage-observation\n"))
            self.assertTrue((folder / "restore-switch-attempt.json").exists())
            self.assertFalse(exported.exists() or (folder / ("restore-switch-" + review + "-closed.json")).exists())
            self.assertEqual(len(accepted), 1)
            active = True
            runner.spec, = accepted
            code, report = run(*export)
            self.assertEqual(code, 2, report)
            self.assertTrue(report["private_stage_target_written"])
            self.assertEqual(report["required_final_postgres_id_sha256"], setup.digest(PG))
            self.assertNotEqual(report["required_final_postgres_id_sha256"], setup.digest(RESTORED))
            self.assertNotIn("verified_final_postgres_id_sha256", report)
            value = setup.ship_common.loads_strict(exported.read_bytes())
            self.assertEqual(value["source_target"], fixture.f.current)
            self.assertEqual(value["restore"], report["ordinary_stage_restore"])
            self.assertEqual(value["restore"]["restored_deployment_sha256"], setup.digest(deployment))
            for private in (SECRET, "EV[", "postgresql://"):
                self.assertNotIn(private, exported.read_text())
            saved = exported.read_bytes()
            self.assertEqual(run(*export)[0], 1)
            self.assertEqual(exported.read_bytes(), saved)

            # The caller lost stdout after a complete create-only publication.
            # A new CLI invocation reopens the original file without replacing it.
            verify = ["--reconcile-reviewed", review, "--observed-stage-target", str(exported)]
            kit.state = setup.object_json(kit.state_path.read_bytes())
            published = exported.stat().st_mtime_ns
            code, checked = run(*verify)
            self.assertEqual(code, 2, checked)
            self.assertTrue(checked["private_stage_target_verified"])
            self.assertNotIn("private_stage_target_written", checked)
            self.assertEqual(checked["ordinary_stage_restore"], value["restore"])
            # Capture the saved contact from the original and the acknowledged deployment.
            # The optional comparison uses real router fields and the existing owner CLI.
            klinik = kit.state["canary"]["fixture"]["descriptor"]["klinik"]
            contact = klinik["conversations"]["a"]
            data = {"id": contact["contact_id"], "profile_name": contact["display_name"],
                    "whatsapp_account": klinik["meta"]["legacy_account_name"],
                    "created_at": "2026-11-26T01:02:03Z", "updated_at": "2026-11-27T10:30:00Z"}
            sample = {"observed_at": "2026-11-27T10:59:00Z", "deployment_id": kit.state["deployment_id"],
                      "method": "GET", "status": 200, "organization_id": klinik["organization_id"],
                      "url": kit.state["canary"]["origin"] + "/api/contacts/" + data["id"], "data": data}
            baseline, restored = folder / "baseline-contact.json", folder / "restored-contact.json"
            setup.save_private(baseline, sample)
            source_pin = setup.ship_common.sha256_bytes(baseline.read_bytes())
            restored_sample = dict(sample, observed_at="2026-11-27T12:20:00Z", deployment_id=deployment)
            setup.save_private(restored, restored_sample)
            def compare(pin=source_pin):
                now, _ = setup.stage_restore_contract.provider_instant("2026-11-27T12:20:01Z")
                with mock.patch.object(setup.ship_common, "utc_now", return_value=now):
                    return run(*verify, "--compare-synthetic-contact", str(baseline), pin, str(restored))
            setup.save_private(restored, dict(restored_sample, data=dict(data, profile_name="changed")))
            self.assertEqual(compare()[0], 1)
            self.assertEqual(list(folder.glob("restore-switch-*-contact-*.json")), [])
            setup.save_private(restored, restored_sample)
            code, comparison = compare()
            self.assertEqual(code, 2, comparison)
            observation = comparison["restored_contact"]
            self.assertEqual(observation["source_sample_sha256"], source_pin)
            self.assertEqual(observation["restored_sample_sha256"], setup.ship_common.sha256_bytes(restored.read_bytes()))
            self.assertEqual(observation["recovery_point"], "2026-11-27T11:00:00Z")
            receipt = folder / ("restore-switch-" + review + "-contact-" + observation["receipt_file_sha256"] + ".json")
            self.assertEqual(setup.ship_common.sha256_bytes(receipt.read_bytes()), observation["receipt_file_sha256"])
            self.assertEqual(setup.object_json(receipt.read_bytes()),
                             {k: v for k, v in observation.items() if k != "receipt_file_sha256"})
            published_receipt = receipt.stat().st_mtime_ns
            self.assertEqual(compare()[1]["restored_contact"], observation)
            self.assertEqual(receipt.stat().st_mtime_ns, published_receipt)
            retained = receipt.read_bytes()
            setup.save_private(receipt, {"incomplete": True})
            self.assertEqual(compare()[0], 1)
            self.assertEqual(setup.object_json(receipt.read_bytes()), {"incomplete": True})
            setup.save_private(receipt, setup.object_json(retained))
            self.assertFalse(comparison["drill_complete"])
            self.assertNotIn(data["id"], json.dumps(comparison))
            self.assertNotIn(data["profile_name"], json.dumps(comparison))
            self.assertEqual(compare("0" * 64)[0], 1)
            for name, wrong in {
                    "missing contact": dict(restored_sample, status=404),
                    "old deployment": sample,
                    "wrong organization": dict(restored_sample, organization_id=PG),
                    "different URL": dict(restored_sample, url=sample["url"] + "?other=1"),
                    "before fork": dict(restored_sample, observed_at="2026-11-27T11:00:01Z"),
                    "future observation": dict(restored_sample, observed_at="2026-11-27T12:21:00Z"),
                    "different data": dict(restored_sample, data=dict(data, profile_name="changed")),
                    "timestamp differs": dict(restored_sample, data=dict(data, updated_at="2026-11-27T10:30:00.000000001Z")),
                    "different account": dict(restored_sample, data=dict(data, whatsapp_account="other")),
                    "extra response": dict(restored_sample, data=dict(data, last_message_preview="unexpected")),
            }.items():
                with self.subTest(name=name):
                    setup.save_private(restored, wrong)
                    self.assertEqual(compare()[0], 1)
            setup.save_private(restored, restored_sample)
            for name, wrong in {
                    "late baseline": dict(sample, observed_at="2026-11-27T11:00:00.000000001Z"),
                    "unlisted contact": dict(sample, data=dict(data, id=PG)),
                    "data newer than capture": dict(sample, data=dict(data, updated_at="2026-11-27T10:59:01Z")),
                    "other deployment": dict(sample, deployment_id=RESTORED),
            }.items():
                with self.subTest(name=name):
                    setup.save_private(baseline, wrong)
                    self.assertEqual(compare(setup.ship_common.sha256_bytes(baseline.read_bytes()))[0], 1)
            self.assertEqual(len(accepted), 1)
            self.assertEqual(list(folder.glob("restore-switch-*-contact-*.json")), [receipt])
            self.assertEqual(exported.stat().st_mtime_ns, published)
            self.assertEqual(exported.read_bytes(), saved)
            different = folder / "wrong-stage-envelope.json"
            altered = dict(value, schema_version=True)
            setup.save_private(different, altered)
            self.assertEqual(run("--reconcile-reviewed", review, "--observed-stage-target", str(different))[0], 1)
            self.assertEqual(setup.object_json(different.read_bytes()), altered)
            missing = folder / "unwritten-stage-envelope.json"
            self.assertEqual(run("--reconcile-reviewed", review, "--observed-stage-target", str(missing))[0], 1)
            self.assertFalse(missing.exists())
            self.assertEqual(run(*verify, "--write-stage-target", str(missing))[0], 1)
            self.assertFalse(missing.exists())
            self.assertEqual(len(accepted), 1)

        # Feed the owner's private export and the accepted provider AppSpec directly into
        # the ordinary deploy and rollback CLIs. Only the transports, clock and release signatures are fixtures.
        staged = RestoreStageTests()
        staged.setUp()
        self.addCleanup(staged.doCleanups)
        staged.envelope = setup.ship_common.loads_strict(saved)
        staged.restore = staged.envelope["restore"]
        spec, = accepted
        staged.world.spec = copy.deepcopy(spec)
        previous = staged.world.deployments[deployment]
        previous["spec"] = copy.deepcopy(spec)
        previous["jobs"][0]["source_image_digest"] = staged.restore["source_images"]["web"]
        old_pin = staged.archive.f.pin.encode("ascii")
        new_pin = setup.ship_common.sha256_value(staged.restore["fingerprints"]).encode("ascii")
        for path, contents in staged.archive.contents.items():
            self.assertIn(old_pin, contents)
            staged.archive.contents[path] = contents.replace(old_pin, new_pin)
        status, output = staged.cli()
        self.assertEqual(status, ship.EXIT_OK, output)
        receipt = next(json.loads(line) for line in output.splitlines() if line.startswith("{"))
        self.assertEqual(receipt["before_spec_sha256"], staged.restore["restored_spec_sha256"])
        self.assertEqual(receipt["before_deployment_sha256"], setup.digest(deployment))
        status, output = staged.cli("rollback", receipt)
        self.assertEqual(status, ship.EXIT_OK, output)
        self.assertEqual(staged.world.spec, spec)

        # Return the simulated provider to its ordinary original target. A re-encrypted
        # acceptance must agree with the actual earlier reconciliation export.
        close = ["--close-original-reviewed", review, "--exclusive-maintenance-window"]
        with (mock.patch.object(Path, "home", return_value=folder.parent),
              mock.patch.object(setup, "Setup", return_value=kit), mock.patch.object(runner, "run", side_effect=gh),
              mock.patch.object(runner, "do", side_effect=do), mock.patch.object(runner, "release_idle", create=True),
              mock.patch.object(runner, "health", create=True),
              mock.patch.object(restore_switch.stage_adapters, "verify_product_signatures")):
            code, reason = run(*close, "--observed-stage-target", str(exported))
            self.assertEqual(code, 1, reason)
            self.assertTrue((folder / "restore-switch-attempt.json").exists())
            self.assertFalse((folder / ("restore-switch-" + review + "-closed.json")).exists())
            active = False
            runner.spec = original_spec
            runner.cluster_inventory = [r for r in runner.cluster_inventory if r["id"] != RESTORED]
            self.assertEqual(run(*close), (1, "staging-setup: refused: restore-close-stage-observation\n"))
            different = folder / "other-stage-observation.json"
            setup.save_private(different, dict(value, schema_version=True))
            code, reason = run(*close, "--observed-stage-target", str(different))
            self.assertEqual(code, 1, reason)
            self.assertIn("restore-close-stage-observation", reason)
            self.assertTrue((folder / "restore-switch-attempt.json").exists())
            self.assertFalse((folder / ("restore-switch-" + review + "-closed.json")).exists())
            for field in ("restored_deployment_sha256", "restored_spec_sha256", "source_images", "fingerprints"):
                with self.subTest(field=field):
                    changed = copy.deepcopy(value)
                    changed["restore"][field] = "f" * 64
                    setup.save_private(different, changed)
                    code, reason = run(*close, "--observed-stage-target", str(different))
                    self.assertEqual(code, 1)
                    self.assertIn("restore-close-stage-observation", reason)
                    self.assertTrue((folder / "restore-switch-attempt.json").exists())
            code, summary = run(*close, "--observed-stage-target", str(exported))
            self.assertEqual(code, 0, summary)
            self.assertEqual(summary["status"], "closed-on-original-target")
            self.assertEqual(summary["verified_final_postgres_id_sha256"], report["required_final_postgres_id_sha256"])
            self.assertFalse(summary["drill_complete"])
            self.assertFalse((folder / "restore-switch-attempt.json").exists())
            sealed = setup.ship_common.loads_strict((folder / ("restore-switch-" + review + "-closed.json")).read_bytes())
            self.assertEqual(sealed["observed_stage_target_sha256"], setup.ship_common.sha256_value(value))
            self.assertEqual(exported.read_bytes(), saved)

    def test_runbook_restores_the_original_target_before_reopening_staging(self):
        text = (setup.ROOT / "docs" / "restore.md").read_text(encoding="utf-8")
        closeout = text.split("### Return staging to its original database", 1)[1].split("## Production fork timing", 1)[0]
        steps = ("pre-drill PostgreSQL cluster", "staging-runtime", "staging-owner",
                 "--close-original-reviewed", "verified_final_postgres_id_sha256",
                 "stage_fixture.py export-target", "ordinary_target_sha256", "STAGING_TARGET_JSON", "reopen staging")
        locations = [closeout.index(step) for step in steps]
        self.assertEqual(locations, sorted(locations))
        for evidence in ("source_postgres_id_sha256", "review_sha256", "component_command_proposal_sha256",
                         "component-response-recorded-source-still-active", "restore-close-stage-observation"):
            with self.subTest(interrupted=evidence):
                self.assertIn(evidence, closeout)
        completion = closeout.split("### Record a successful staging drill", 1)[1]
        for evidence in ("receipt_file_sha256", "13 CRM checks", "closed-on-original-target",
                         "staging_restore", "drills.json"):
            self.assertIn(evidence, completion)

    def test_real_restore_documents_both_target_updates_and_protected_dry_run(self):
        runbook = setup.ROOT / "docs" / "restore.md"
        self.assertTrue(runbook.is_file(), "missing database restore runbook")
        text = runbook.read_text(encoding="utf-8")
        for reference in ("PRODUCTION_TARGET_JSON", "postgres_cluster_id", "release/deployment/ship-target.json",
                          "cluster_name_sha256", "dry-run"):
            with self.subTest(reference=reference):
                self.assertIn(reference, text)


class ProductionForkEvidenceTests(unittest.TestCase):
    def setUp(self):
        import verify_fork

        self.reader = verify_fork
        self.target = json.dumps({"app_id_sha256": setup.digest(APP), "postgres": {
            "cluster_name_sha256": setup.digest("prod-source"), "version": "17", "region": "sgp1"}}).encode()
        self.rules = {"rules": [{"type": "app", "value": APP}]}

    def event(self, second, method, resource, status, *, sent=None, received=None):
        request = {"method": method, "url": self.reader.API + resource}
        response = {"status": status}
        if sent is not None:
            request["postData"] = {"text": json.dumps(sent)}
        if received is not None:
            response["content"] = {"text": json.dumps(received)}
        return {"startedDateTime": f"2026-11-27T08:00:{second:02}Z", "time": 100,
                "request": request, "response": response}

    def events(self):
        source = {"id": PG, "name": "prod-source", "engine": "pg", "region": "sgp1", "version": "17", "status": "online"}
        fork = {**source, "id": RESTORED, "name": "prod-fork"}
        path = "/" + RESTORED
        return [self.event(0, "GET", "/" + PG, 200, received={"database": source}),
                self.event(1, "POST", "", 201, sent={"name": fork["name"], "backup_restore": {"database_name": source["name"]}},
                           received={"database": {**fork, "status": "creating"}}),
                self.event(2, "GET", path + "/firewall", 200, received={"rules": []}),
                self.event(3, "PUT", path + "/firewall", 204, sent=self.rules),
                self.event(4, "GET", path + "/firewall", 200, received=self.rules),
                self.event(5, "GET", path, 200, received={"database": fork}),
                self.event(6, "DELETE", path, 204),
                self.event(7, "GET", path, 404, received={"id": "not_found"})]

    def verify(self, events, *, required=True):
        raw = json.dumps({"log": {"version": "1.2", "entries": events}}).encode()
        return self.reader.verify(raw, self.reader.digest(raw), self.target, self.reader.digest(self.target),
                                  setup.digest(PG), require_app_firewall=required)

    def test_owner_archive_binds_replacement_and_readback_to_the_production_app(self):
        result = self.verify(self.events())
        self.assertEqual(result["trusted_sources"], {"app_id_sha256": setup.digest(APP),
                         "first_update_accepted_utc": "2026-11-27T08:00:03.100000Z",
                         "app_only_readback_utc": "2026-11-27T08:00:04.100000Z"})
        self.assertEqual(result["fork_id_sha256"], setup.digest(RESTORED))
        self.assertEqual(result["elapsed_seconds"], "4.1")
        self.assertNotIn(APP, json.dumps(result))

    def test_timing_only_archive_requires_separate_firewall_evidence(self):
        rows = self.events()
        timing = rows[:2] + rows[5:]
        self.assertNotIn("trusted_sources", self.verify(timing, required=False))
        with self.assertRaises(self.reader.EvidenceError):
            self.verify(timing)

    def test_operator_command_requires_matching_firewall_evidence_when_requested(self):
        with tempfile.TemporaryDirectory() as work:
            archive, target = (Path(work) / name for name in ("fork.har", "target.json"))
            target.write_bytes(self.target)
            rows = self.events()
            for label, events, code in (("complete", rows, 0), ("timing only", rows[:2] + rows[5:], 1)):
                with self.subTest(label=label):
                    data = json.dumps({"log": {"version": "1.2", "entries": events}}).encode()
                    archive.write_bytes(data)
                    argv = [sys.executable, "-I", "-S", "-B", self.reader.__file__, "--archive", str(archive),
                            "--archive-sha256", self.reader.digest(data), "--ship-target", str(target),
                            "--ship-target-sha256", self.reader.digest(self.target),
                            "--source-id-sha256", setup.digest(PG), "--require-app-firewall"]
                    result = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
                    self.assertEqual(result.returncode, code, result.stderr)
                    self.assertNotIn(APP, result.stdout + result.stderr)
                    if code == 0:
                        self.assertEqual(json.loads(result.stdout)["trusted_sources"]["app_id_sha256"], setup.digest(APP))
                    else:
                        self.assertEqual(result.stdout, "")
                        self.assertIn("Evidence refused", result.stderr)

    def test_wrong_rule_target_operation_or_order_refuses_the_firewall_claim(self):
        path = "/" + RESTORED + "/firewall"
        for label, index, replacement in (
            ("other cluster", 3, self.event(3, "PUT", "/" + PG + "/firewall", 204, sent=self.rules)),
            ("another app", 3, self.event(3, "PUT", path, 204, sent={"rules": [{"type": "app", "value": DEPLOY}]})),
            ("extra source", 4, self.event(4, "GET", path, 200, received={"rules": self.rules["rules"] * 2})),
            ("different type", 4, self.event(4, "GET", path, 200, received={"rules": [{"type": "tag", "value": APP}]})),
            ("empty readback", 4, self.event(4, "GET", path, 200, received={"rules": []})),
            ("failed update", 3, self.event(3, "PUT", path, 503, sent=self.rules)),
            ("unconfirmed", 4, self.event(4, "GET", path, 503)),
            ("unsupported operation", 3, self.event(3, "PATCH", path, 200, sent=self.rules)),
            ("only before the write", 4, self.event(4, "PUT", path, 204, sent=self.rules)),
            ("after delete", 7, self.event(7, "GET", path, 200, received=self.rules)),
        ):
            with self.subTest(label=label), self.assertRaises(self.reader.EvidenceError):
                entries = self.events()
                entries[index] = replacement
                self.verify(entries)

    def test_failed_update_does_not_replace_a_confirmed_write_or_readback(self):
        entries = self.events()
        path = "/" + RESTORED + "/firewall"
        entries[2] = self.event(2, "PUT", path, 503, sent=self.rules)
        self.assertIn("trusted_sources", self.verify(entries))
        entries.insert(5, self.event(4, "PUT", path, 503, sent=self.rules))
        entries[5]["startedDateTime"] = "2026-11-27T08:00:04.200000Z"
        with self.assertRaises(self.reader.EvidenceError):
            self.verify(entries)


class ConfigNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / "rereply-staging"
        self.directory.mkdir(mode=0o700)
        self.config = self.directory / "doctl.yaml"
        self.config.write_text(DOCTL_DEFAULTS)
        self.config.chmod(0o600)
        self.runner = FakeRunner()
        self.team_hash = setup.digest(self.runner.team["uuid"])
        self.environment = mock.patch.dict(os.environ, {key: value for key, value in os.environ.items() if key not in setup.AMBIENT}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def normalize(self):
        setup.normalize_doctl_config(self.config, self.team_hash, self.runner)

    def assert_preserved(self, reason):
        original = self.config.read_bytes()
        with self.assertRaisesRegex(setup.Refused, reason): self.normalize()
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.config])
        self.assertEqual(self.runner.writes, [])
        self.assertEqual(self.runner.containers, [])

    def test_defaults_are_discarded_before_the_only_provider_read(self):
        with self.assertRaisesRegex(setup.Refused, "staging-config-shape"):
            setup.check_doctl_config(self.config)
        original = self.runner.do

        def account(config, *args, **kwargs):
            self.assertEqual(args, ("account", "get"))
            self.assertNotEqual(config, self.config)
            setup.check_doctl_config(config)
            self.assertNotIn("compute:", config.read_text())
            self.assertIn("api-url: https://api.digitalocean.com", config.read_text())
            self.assertEqual(self.config.read_text(), DOCTL_DEFAULTS)
            return original(config, *args, **kwargs)

        self.runner.do = account
        self.normalize()
        expected = ('access-token: ""\napi-url: https://api.digitalocean.com\nauth-contexts:\n'
                    '  rereply-staging: synthetic-staging-token\ncontext: rereply-staging\n')
        self.assertEqual(self.config.read_text(), expected)
        self.assertEqual([call for call in self.runner.calls if call[0] != "powershell.exe"], [["account", "get"]])
        self.assertEqual(list(self.directory.iterdir()), [self.config])
        self.runner.do = original
        self.normalize()  # Minimal output is stable and still identity-checked.
        self.assertEqual(self.config.read_text(), expected)

    def test_explicit_switch_and_real_context_key_are_required(self):
        for before, after, code in (
            ("context: rereply-staging", "context: default", "staging-config-contexts"),
            ("context: rereply-staging", "current-context: rereply-staging", "staging-config-context-key"),
            ("context: rereply-staging", "context: another-team", "staging-config-contexts"),
        ):
            with self.subTest(after=after):
                self.config.write_text(DOCTL_DEFAULTS.replace(before, after))
                self.assert_preserved(code)

    def test_ambiguous_or_foreign_authentication_is_rejected_without_account_read(self):
        for before, after, code in (
            ('access-token: ""', 'access-token: foreign-global-token', "staging-config-global-token"),
            ('api-url: ""', 'api-url: https://foreign.invalid', "staging-config-api"),
            ('api-url: ""', 'api-url: ""\napi-url: https://api.digitalocean.com', "staging-config-duplicate"),
            ('context: rereply-staging', 'context: rereply-staging\ncontext: default', "staging-config-duplicate"),
            ('    rereply-staging: synthetic-staging-token', '    rereply-staging: synthetic-staging-token\n    production: another-token', "staging-config-contexts"),
            ('    default: "true"', '    default: another-token', "staging-config-contexts"),
            ('    rereply-staging: synthetic-staging-token', '    rereply-staging: one\n    rereply-staging: two', "staging-config-duplicate"),
            ('    rereply-staging: synthetic-staging-token', '    rereply-staging: *alias', "staging-config-shape"),
            ('auth-contexts:', 'auth-contexts: {rereply-staging: synthetic}', "staging-config-shape"),
        ):
            with self.subTest(code=code, after=after):
                self.config.write_text(DOCTL_DEFAULTS.replace(before, after))
                self.assert_preserved(code)
        self.assertNotIn(["account", "get"], self.runner.calls)

    def test_every_ambient_override_is_rejected_before_provider_read(self):
        for key in setup.AMBIENT:
            with self.subTest(key=key), mock.patch.dict(os.environ, {key: ""}):
                self.assert_preserved("ambient-digitalocean-credential")
        self.assertEqual(self.runner.calls, [])

    def test_foreign_token_team_leaves_original_unchanged(self):
        for field, value in (("uuid", "foreign-team"), ("name", "Production")):
            with self.subTest(field=field):
                original = self.runner.team.copy()
                self.runner.team[field] = value
                self.assert_preserved("wrong-staging-team")
                self.runner.team = original

    def test_concurrent_config_change_is_not_overwritten(self):
        original = self.runner.do
        replacement = DOCTL_DEFAULTS + "# user changed this during the account read\n"

        def changed(config, *args, **kwargs):
            self.config.write_text(replacement)
            return original(config, *args, **kwargs)

        self.runner.do = changed
        with self.assertRaisesRegex(setup.Refused, "staging-config-changed"): self.normalize()
        self.assertEqual(self.config.read_text(), replacement)
        self.assertEqual(list(self.directory.iterdir()), [self.config])

    def test_cli_success_and_failure_do_not_print_tokens_or_team_identifiers(self):
        for valid in (True, False):
            with self.subTest(valid=valid):
                self.config.write_text(DOCTL_DEFAULTS)
                self.runner.team["name"] = "ReReply Staging" if valid else "Production"
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(setup, "Runner", return_value=self.runner), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    result = setup.main(["normalize-config", "--doctl-config", str(self.config), "--team-sha256", self.team_hash])
                self.assertEqual(result, 0 if valid else 1)
                for private in ("synthetic-staging-token", self.runner.team["uuid"], str(self.config)):
                    self.assertNotIn(private, out.getvalue() + err.getvalue())
                if valid: self.assertEqual(out.getvalue(), "staging-config: normalized\n")
                else: self.assertIn("wrong-staging-team", err.getvalue())

    @unittest.skipUnless(shutil.which("doctl"), "optional real doctl configuration compatibility")
    def test_real_doctl_switch_output_and_normalized_context_selection(self):
        # auth switch/list are local-only in doctl; no API call uses this token.
        # Generate the full installed-doctl output instead of relying solely on
        # our small representative fixture. Never load the user's config.
        self.config.write_text('access-token: ""\nauth-contexts:\n  rereply-staging: synthetic-staging-token\ncontext: default\n')
        args = [shutil.which("doctl"), "--config", str(self.config)]
        subprocess.run([*args, "auth", "switch", "--context", "rereply-staging"], capture_output=True, check=True)
        expanded = self.config.read_text()
        self.assertIn("apps:", expanded)
        self.assertIn("context: rereply-staging", expanded)
        self.normalize()
        result = subprocess.run([*args, "auth", "list", "--output", "json"], capture_output=True, check=True)
        contexts = json.loads(result.stdout)
        selected = [item["name"] for item in contexts if item["current"]]
        self.assertEqual(selected, ["rereply-staging"])


@unittest.skipUnless(os.name == "nt", "Windows ACL behavior")
class WindowsPrivateStateTests(unittest.TestCase):
    def test_normalization_preserves_private_acl_and_refuses_extra_reader(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "rereply-staging"
            runner = setup.Runner()
            setup.private_directory(directory, runner)
            config = directory / "doctl.yaml"
            config.write_text(DOCTL_DEFAULTS)
            team = {"name": "ReReply Staging", "uuid": "synthetic-staging-team"}
            with mock.patch.object(runner, "do", return_value=[{"status": "active", "team": team}]), mock.patch.dict(os.environ, {key: value for key, value in os.environ.items() if key not in setup.AMBIENT}, clear=True):
                setup.normalize_doctl_config(config, setup.digest(team["uuid"]), runner)
            setup.check_private_state(config, runner)
            before = config.read_bytes()
            runner.run(["icacls", str(config), "/grant", "*S-1-1-0:(R)"])
            with mock.patch.object(runner, "do") as provider, mock.patch.dict(os.environ, {key: value for key, value in os.environ.items() if key not in setup.AMBIENT}, clear=True):
                with self.assertRaises(setup.Refused): setup.normalize_doctl_config(config, setup.digest(team["uuid"]), runner)
                provider.assert_not_called()
            self.assertEqual(config.read_bytes(), before)

    def test_replaces_explicit_directory_grants_and_refuses_file_grants(self):
        # Synthetic temporary files only. Exercise real Windows ACLs rather than
        # asserting that an expected PowerShell command string was constructed.
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "rereply-staging"
            directory.mkdir()
            runner = setup.Runner()
            runner.run(["icacls", str(directory), "/grant", "*S-1-1-0:(OI)(CI)(R)"])
            setup.private_directory(directory, runner)
            state = directory / "state.json"
            setup.save_private(state, {"synthetic": True})
            setup.check_private_state(state, runner)
            runner.run(["icacls", str(state), "/grant", "*S-1-1-0:(R)"])
            with self.assertRaises(setup.Refused): setup.check_private_state(state, runner)


if __name__ == "__main__":
    unittest.main()
