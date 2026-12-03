"""Offline protected staging restore preflight using an actual owner-side plan and fake HTTP."""
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import unittest

from unittest import mock
import setup
import stage_restore
import restore_preflight_receipt as collector
from test_setup import APP, DEPLOY, PG, RESTORED, SECRET, SOURCE, VK, VPC
import test_setup
import test_stage


class PreflightTests(unittest.TestCase):
    def setUp(self):
        fixture = test_setup.SetupTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        audit = fixture.audit_args(fixture.prepare_fork_audit())
        target_file, self.current, self.target = fixture.proposed_restore_target()
        self.kit = fixture.kit
        plan = self.kit.restore_plan(fixture.target["team_sha256"], RESTORED, fork_audit=audit, proposed_stage_target=target_file)
        self.record, self.pin = plan["protected_preflight"], plan["protected_preflight_sha256"]
        self.runner = fixture.runner
        self.env = test_stage.CLITests().environment()
        self.env.update(STAGING_TARGET_JSON=json.dumps(self.current), GITHUB_WORKFLOW_SHA=SOURCE, GITHUB_SHA=SOURCE,
                        GITHUB_JOB="deploy-staging")
        self.calls = []
        self.responses = {"/v2/account": {"account": {"status": "active", "team": self.runner.team}},
            "/v2/apps?page=1&per_page=200": {"apps": [{"id": APP}], "meta": {"total": 1}},
            "/v2/databases": {"databases": self.runner.cluster_inventory},
            "/v2/apps/" + APP: {"app": self.runner.do(None, "apps", "get", APP)[0]},
            "/v2/apps/" + APP + "/deployments/" + DEPLOY: {"deployment": self.runner.do(None, "apps", "get-deployment", APP, DEPLOY)[0]}}
        for identity, rules in self.runner.rules.items():
            self.responses[f"/v2/databases/{identity}/firewall"] = {"rules": rules}
        self.file = fixture.base / "fingerprints.json"
        self.file.write_text(json.dumps(self.record))
        self.opener = mock.Mock()
        def opened(request, timeout):
            path = request.full_url.removeprefix(setup.ship_common.API_ORIGIN)
            self.calls.append((request.get_method(), path))
            self.assertEqual(request.get_method(), "GET")
            self.assertIsNone(request.data)
            return test_stage.Response(request.full_url, self.responses[path])
        self.opener.open.side_effect = opened

    def run_preflight(self, env=None, pin=None):
        actual = dict(self.env if env is None else env)
        outcome = stage_restore.verify(actual, self.record, pin or self.pin, self.kit.staging_pins,
                                       self.kit.production, self.kit.template, opener=self.opener)
        self.assertNotIn("STAGING_DO_TOKEN", actual)
        return outcome

    def test_verified_source_and_exact_three_clusters_without_credentials_in_evidence(self):
        result = self.run_preflight()
        self.assertTrue(result["source_deployment_verified"])
        self.assertTrue(result["three_cluster_inventory_verified"])
        self.assertEqual(result["configured_database_roles"], {"staging-runtime": "rereply_app", "staging-owner": "doadmin"})
        self.assertTrue(result["staging_team_verified"])
        self.assertFalse(result["effective_database_users_verified"])
        self.assertFalse(result["update_authorized"])
        self.assertEqual(result["provider_writes"], 0)
        self.assertEqual(result["review_sha256"], self.record["review_sha256"])
        self.assertEqual(len(self.calls), 16)
        for identity in (PG, RESTORED, VK):
            self.assertEqual(self.calls.count(("GET", f"/v2/databases/{identity}/firewall")), 2)
        for value in (PG, VK, RESTORED, VPC, APP, DEPLOY, SECRET, "postgresql://", "pitr-hour-one"):
            self.assertNotIn(value, json.dumps([result, self.record]))

    def test_component_target_uses_reviewed_distinct_private_endpoints(self):
        record = self.record
        self.assertEqual(record["schema_version"], 2)
        self.assertNotEqual(record["source_private_endpoint_sha256"], record["restored_private_endpoint_sha256"])
        self.assertEqual(record["restored_private_endpoint_sha256"],
                         setup.digest(self.kit.postgres_endpoint(RESTORED, private=True)))
        observed = self.run_preflight()
        self.assertEqual(observed["component_session_target"], {
            "restored_private_endpoint_sha256": record["restored_private_endpoint_sha256"],
            "restored_postgres_id_sha256": record["restored_postgres_id_sha256"],
            "protected_preflight_sha256": self.pin})
        self.assertFalse(observed["effective_database_users_verified"])
        self.assertFalse(observed["update_authorized"])
        self.record = {k:v for k,v in record.items() if k not in (
            "source_private_endpoint_sha256", "restored_private_endpoint_sha256")}
        self.record["schema_version"] = 1
        self.assertNotIn("component_session_target",
                         self.run_preflight(pin=setup.ship_common.sha256_value(self.record)))
        self.record = dict(record, restored_private_endpoint_sha256=record["source_private_endpoint_sha256"])
        self.calls.clear()
        with self.assertRaises(setup.ship_common.ReleaseError):
            self.run_preflight(pin=setup.ship_common.sha256_value(self.record))
        self.assertEqual(self.calls, [])

    def test_owner_endpoint_drift_cannot_produce_component_pins(self):
        case = test_setup.SetupTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        audit = case.audit_args(case.prepare_fork_audit())
        target_file, _, _ = case.proposed_restore_target()
        original = case.kit.postgres_endpoint
        seen = []
        def changed(identity, *, private):
            value = original(identity, private=private)
            if identity == RESTORED and seen:
                return "changed.invalid:25060"
            if identity == RESTORED:
                seen.append(identity)
            return value
        with mock.patch.object(case.kit, "postgres_endpoint", side_effect=changed):
            with self.assertRaisesRegex(setup.Refused, "restore-endpoint-changed"):
                case.kit.restore_plan(case.target["team_sha256"], RESTORED, fork_audit=audit, proposed_stage_target=target_file)
        self.assertFalse(case.runner.writes)

    def test_foreign_cluster_or_untrusted_restored_firewall_or_app_drift_refuses(self):
        original = copy.deepcopy(self.responses)
        for case in ("fourth", "missing-source", "wrong-restored-name", "wrong-vpc", "wrong-created",
                     "wrong-firewall", "pending-app", "secret-drift", "runtime-role"):
            with self.subTest(case=case):
                self.responses = copy.deepcopy(original)
                clusters = self.responses["/v2/databases"]["databases"]
                app = self.responses["/v2/apps/" + APP]["app"]
                if case == "fourth": clusters.append(dict(clusters[-1], id=APP))
                if case == "missing-source": del clusters[0]
                if case == "wrong-restored-name": clusters[-1]["name"] = "other"
                if case == "wrong-vpc": clusters[-1]["private_network_uuid"] = APP
                if case == "wrong-created": clusters[-1]["created_at"] = "2026-11-27T12:00:11Z"
                if case == "wrong-firewall": self.responses[f"/v2/databases/{RESTORED}/firewall"]["rules"] = [{"type":"app","value":PG}]
                if case == "pending-app": app["pending_deployment"] = {"id": VK}
                if case == "secret-drift": next(e for e in app["spec"]["services"][0]["envs"] if e["type"] == "SECRET")["value"] += "-other"
                if case == "runtime-role": next(db for db in app["spec"]["databases"] if db["name"] == "staging-runtime")["db_user"] = "doadmin"
                with self.assertRaises(setup.ship_common.ReleaseError):
                    self.run_preflight()
        self.assertTrue(all(method == "GET" for method, _ in self.calls))

    def test_second_inventory_drift_is_refused(self):
        original = self.opener.open.side_effect
        db_path = "/v2/databases"
        def drift(request, timeout):
            if request.full_url.endswith(db_path) and ("GET", db_path) in self.calls:
                self.responses[db_path]["databases"][-1]["region"] = "nyc3"
            return original(request, timeout)
        self.opener.open.side_effect = drift
        with self.assertRaises(setup.ship_common.ReleaseError):
            self.run_preflight()
        self.assertEqual(self.calls.count(("GET", db_path)), 2)

    def test_preflight_client_cannot_update_or_read_an_unbound_database_resource(self):
        client = stage_restore.ReadClient(self.current, self.env["STAGING_DO_TOKEN"], self.kit.staging_pins,
                                          self.record["restored_postgres_id_sha256"], self.opener)
        with self.assertRaisesRegex(setup.ship_common.ReleaseError, "cannot-mutate"):
            client.put_app_once({})
        for suffix in (f"databases/{DEPLOY}/firewall", f"databases/{RESTORED}/users", f"databases/{RESTORED}"):
            with self.assertRaisesRegex(setup.ship_common.ReleaseError, "stage-path"):
                client._get("/v2/" + suffix, "test")
        self.assertEqual(self.calls, [])
        client.scrub()

    def test_hosted_isolated_entry_point_and_sdk_timestamp_representation(self):
        self.responses["/v2/apps/" + APP]["app"]["updated_at"] = "2026-11-27T12:00:10.000000000+00:00"
        self.assertTrue(self.run_preflight()["source_deployment_verified"])
        help_run = subprocess.run([sys.executable, "-I", "-S", "-B", stage_restore.__file__, "--help"],
                                  capture_output=True, timeout=8)
        self.assertEqual(help_run.returncode, 0, help_run.stderr)

    def test_normal_command_reads_only_public_fingerprints(self):
        values = {"ship-target.json": self.kit.production, "ship-target-staging.json": self.kit.staging_pins,
                  "app-spec.template.yaml": self.kit.template}
        out = io.StringIO()
        with (mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out),
              mock.patch("urllib.request.build_opener", return_value=self.opener),
              mock.patch.object(stage_restore.common, "load_json", side_effect=lambda path, *_, **kw: values[path.name])):
            self.assertEqual(stage_restore.main(["--fingerprints", str(self.file), "--expected-sha256", self.pin]), 0)
            self.assertNotIn("STAGING_DO_TOKEN", os.environ)
        self.assertTrue(json.loads(out.getvalue())["three_cluster_inventory_verified"])
        self.assertEqual(len(self.calls), 16)

    def test_manual_release_dispatch_and_authenticated_owner_readback(self):
        actor = setup.ship_common.APPROVER_LOGIN
        env = dict(self.env, GITHUB_ACTOR=actor, GITHUB_TRIGGERING_ACTOR=actor, GITHUB_REPOSITORY_OWNER=actor,
                   GITHUB_ACTOR_ID="32", GITHUB_REPOSITORY_OWNER_ID="32", RELEASE_INPUT_MODE="stage-restore-preflight",
                   RESTORE_FINGERPRINTS=json.dumps(self.record), RESTORE_PREFLIGHT_SHA256=self.pin,
                   CANDIDATE_B64="", CANDIDATE_SHA256="")
        values = {"ship-target.json": self.kit.production, "ship-target-staging.json": self.kit.staging_pins,
                  "app-spec.template.yaml": self.kit.template}
        stdout = io.StringIO()
        prepared = subprocess.run([sys.executable, "-I", "-S", "-B", collector.__file__, "--dispatch-inputs",
                                   "--fingerprints", str(self.file), "--expected-sha256", self.pin],
                                  capture_output=True, timeout=8, check=True)
        inputs = json.loads(prepared.stdout)
        self.assertEqual(inputs["mode"], env["RELEASE_INPUT_MODE"])
        self.assertEqual(json.loads(inputs["restore_fingerprints"]), self.record)
        self.assertEqual(inputs["restore_preflight_sha256"], self.pin)
        with self.assertRaises(setup.ship_common.ReleaseError):
            collector.dispatch_inputs({**self.record, "private_value": SECRET}, self.pin)
        with (mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(stdout),
              mock.patch("urllib.request.build_opener", return_value=self.opener),
              mock.patch.object(stage_restore.common,"load_json", side_effect=lambda path,*_,**kw: values[path.name])):
            self.assertEqual(stage_restore.main(["--dispatch-preflight"]),0)
        self.assertEqual(len(self.calls),16)
        for secret in (APP,PG,DEPLOY,RESTORED,SECRET,env["STAGING_DO_TOKEN"]):
            self.assertNotIn(secret,stdout.getvalue())

        run_id = env["GITHUB_RUN_ID"]
        owner = {"id":32,"type":"User","login":actor}
        repo = {"id":collector.history.record_transport.REPOSITORY_ID,"full_name":setup.REPOSITORY,"owner":owner}
        run = {"id":int(run_id),"repository":repo,"head_repository":repo,"actor":owner,"triggering_actor":owner,
               "head_sha":SOURCE,"path":collector.common.SHIP_WORKFLOW_PATH,"head_branch":"main","run_attempt":1,
               "event":"workflow_dispatch","status":"completed","conclusion":"success","updated_at":"2026-11-27T12:03:00Z","workflow_id":43}
        job = {"id":89,"run_id":int(run_id),"run_attempt":1,"head_sha":SOURCE,"name":"Release staging",
               "status":"completed","conclusion":"success","steps":[{"name":"Verify and deploy staging","status":"completed","conclusion":"success"}]}
        stamp = b"2026-11-27T12:02:00.1234567Z "
        line = stamp+stdout.getvalue().encode()
        def collect(*,first=None,last=None,jobs=None,log=None):
            first = run if first is None else first
            jobs = [job,{"conclusion":"skipped"}] if jobs is None else jobs
            raw = [json.dumps(first).encode(),json.dumps({"total_count":len(jobs),"jobs":jobs}).encode(),
                   line if log is None else log,json.dumps(first if last is None else last).encode()]
            runner = mock.Mock()
            runner.run.side_effect = raw
            result = collector.collect(runner,run_id,self.record,self.pin)
            base = "/repos/"+setup.REPOSITORY+"/actions/"
            self.assertEqual([call.args[0] for call in runner.run.call_args_list],[
                ["gh","api","--hostname","github.com","--method","GET",base+path] for path in
                ("runs/"+run_id,"runs/"+run_id+"/attempts/1/jobs?per_page=100","jobs/89/logs","runs/"+run_id)])
            return result
        accepted = collect()
        self.assertEqual(accepted["receipt"],self.run_preflight())
        self.assertEqual(accepted["receipt_sha256"],stage_restore.common.sha256_value(accepted["receipt"]))
        for changes in ({"first":dict(run,actor=dict(owner,id=33))},{"first":dict(run,head_sha="0"*40)},
                        {"first":dict(run,repository=dict(repo,id=1))},{"first":dict(run,path="other.yml")},
                        {"first":dict(run,run_attempt=2)},{"first":dict(run,conclusion="failure")},
                        {"last":dict(run,updated_at="different")},{"jobs":[job,job]},
                        {"jobs":[dict(job,head_sha="e"*40)]},{"jobs":[dict(job,steps=[])]},{"log":line+line},
                        {"log":line.replace(b'"provider_writes":0',b'"provider_writes":1')},{"log":b"no receipt\n"}):
            with self.subTest(changes=list(changes)), self.assertRaises(setup.ship_common.ReleaseError):
                collect(**changes)

        for field,value in (("GITHUB_ACTOR","different"),("GITHUB_TRIGGERING_ACTOR","different"),
                            ("GITHUB_ACTOR_ID","33"),("GITHUB_REPOSITORY_OWNER_ID",""),("GITHUB_RUN_ATTEMPT","2"),
                            ("GITHUB_JOB","production"),("SHIP_DRILL","health-fail"),("SHIP_TARGET_RELEASE","prod-0000"),
                            ("RELEASE_INPUT_MODE","stage"),("CANDIDATE_B64","mixed"),("PLAN_LATEST_RELEASE","prod-0000"),
                            ("RESTORE_FINGERPRINTS",'{"schema_version":1}'),("RESTORE_FINGERPRINTS", "x"*16385)):
            with self.subTest(field=field), self.assertRaises(setup.ship_common.ReleaseError):
                stage_restore.dispatch_review({**env,field:value})

    def test_wrong_receipt_target_release_or_ambient_secret_never_reads_provider(self):
        for env, pin in ((self.env, "0" * 64),
                         (dict(self.env, STAGING_TARGET_JSON=json.dumps(self.target)), self.pin),
                         (dict(self.env, GITHUB_JOB="e2e-staging"), self.pin),
                         (dict(self.env, SHIP_DO_TOKEN=SECRET), self.pin),
                         (dict(self.env, GITHUB_SHA="e" * 40, GITHUB_WORKFLOW_SHA="e" * 40), self.pin)):
            with self.assertRaises(setup.ship_common.ReleaseError):
                self.run_preflight(env, pin)
            self.assertEqual(self.calls, [])
