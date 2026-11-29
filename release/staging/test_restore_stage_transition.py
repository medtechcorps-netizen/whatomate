"""Drive the ordinary stage, CRM report and cross-job rollback over an offline restored inventory."""
import base64
import copy
from datetime import datetime, timezone
import io
import json
from types import SimpleNamespace
import unittest
from unittest import mock

import stage
import stage_fixture
import stage_report
import stage_restore_transition as transition
import test_restore_session_logs as archived
import test_stage
import test_stage_fixture
import test_stage_report

common = stage.common
STAGE_RUN = "78243901"
OWNER = {"type": "User", "login": common.APPROVER_LOGIN, "id": 1921}


class RestoreStageTests(unittest.TestCase):
    def setUp(self):
        archive = self.archive = archived.SessionArchiveTests()
        archive.setUp()
        self.addCleanup(archive.doCleanups)
        archive.use_component_commands()
        archive.spec = stage.contract.set_images(archive.spec,test_stage.IMAGES)
        archive.app["spec"] = archive.dep["spec"] = archive.spec
        archive.dep["jobs"][0]["source_image_digest"] = test_stage.IMAGES["web"]
        archive.binding["restored_spec_sha256"] = stage.contract.spec_fingerprint(archive.spec)
        f = archive.f
        self.source = f.record["source_sha"]
        self.restore = {"schema_version": 1, "fingerprints": f.record, "source_images": test_stage.IMAGES,
                        "restored_deployment_sha256": archive.binding["restored_deployment_sha256"],
                        "restored_spec_sha256": archive.binding["restored_spec_sha256"]}
        self.envelope = {"schema_version": 1, "profile": "staging-restore", "source_target": f.current, "restore": self.restore}
        self.event = {"inputs": {"mode": "stage", "drill": "none", "target_release": ""}, "ref": "refs/heads/main",
                      "repository": {"id": transition.record_transport.REPOSITORY_ID, "full_name": common.REPOSITORY},
                      "sender": OWNER}
        self.event_file = f.file.parent / "event.json"
        self.event_file.write_bytes(common.canonical_file_bytes(self.event))
        self.world = test_stage.World()
        self.world.active = archived.NEW
        self.world.spec = copy.deepcopy(archive.spec)
        self.world.deployments = {archived.NEW: copy.deepcopy(archive.dep)}
        self.origin = f.current["origin"]
        self.files = {}
        for name, value in (("production", f.kit.production), ("pins", f.kit.staging_pins), ("template", f.kit.template)):
            file = f.file.parent / (name + ".json")
            file.write_bytes(common.canonical_file_bytes(value))
            self.files[name] = file
        self.requests = []
        def opened(request, timeout):
            path = request.full_url.removeprefix(common.API_ORIGIN)
            method = request.get_method()
            self.requests.append((method, path))
            prefix = "/v2/apps/" + f.current["app_id"]
            if method == "PUT":
                self.assertEqual(path, prefix)
                payload = json.loads(request.data)
                self.assertIs(payload["update_all_source_versions"], False)
                body = test_stage.FakeClient(self.world,True).put_app_once(payload["spec"])
            elif path == prefix:
                body = {"app": dict(self.world.app(), default_ingress=self.origin)}
            elif "/components/" in path:
                body = f.responses[path]
            elif path.startswith(prefix + "/deployments/"):
                body = {"deployment": self.world.deployments[path.split("/")[-1]]}
            else:
                body = f.responses[path]
            return test_stage.Response(request.full_url, body)
        f.opener.open.side_effect = opened

    def cli(self, command="deploy", receipt=None, candidate_images=None, **changes):
        f = self.archive.f
        candidate = dict(test_stage.candidate(), sha=self.source, workflow_sha=self.source, built_at="2026-11-27T14:05:00Z",
                         trivy={"db_updated_at": "2026-11-27T13:05:00Z", "active_exceptions": 0})
        if candidate_images is not None:
            candidate["images"] = candidate_images
        raw = common.canonical_file_bytes(candidate)
        env = dict(f.env, CANDIDATE_B64=base64.b64encode(raw).decode(), CANDIDATE_SHA256=common.sha256_bytes(raw),
                   GITHUB_RUN_ID=STAGE_RUN, GITHUB_EVENT_PATH=str(self.event_file), SHIP_DRILL="none",
                   STAGING_TARGET_JSON=json.dumps(self.envelope),
                   GITHUB_ACTOR=OWNER["login"], GITHUB_TRIGGERING_ACTOR=OWNER["login"], GITHUB_REPOSITORY_OWNER=OWNER["login"],
                   GITHUB_ACTOR_ID=str(OWNER["id"]), GITHUB_REPOSITORY_OWNER_ID=str(OWNER["id"]),
                   GITHUB_JOB="deploy-staging" if command == "deploy" else "staging-rollback")
        if receipt is not None:
            wire = stage.contract.receipt_bytes(receipt)
            env.update(STAGE_RECEIPT_B64=base64.b64encode(wire).decode(), STAGE_RECEIPT_SHA256=common.sha256_bytes(wire))
        env.update(changes)
        def verify(images, source=None):
            self.assertIn(images, (self.restore["source_images"], candidate["images"]))
            self.assertIn(source, (None,self.source))
            return self.source
        logs = io.StringIO()
        deps = stage.ship.Deps(target_path=self.files["production"], opener=f.opener, stdout=logs,
            clock=lambda:datetime(2026,11,27,14,10,tzinfo=timezone.utc), sleeper=lambda _:None, poll_limit=3,
            https_request=lambda url:self.world.request(url.replace(self.origin, test_stage.ORIGIN)))
        adapters = SimpleNamespace(verify_products=verify, verify_staging=lambda v:v["source_sha"], verify_plan=lambda *args:True)
        with mock.patch.object(transition.archives, "download", side_effect=self.archive.contents.__getitem__):
            code = stage.main([command],env,deps,adapter_factory=lambda *args:adapters,
                              pins_path=self.files["pins"],template_path=self.files["template"])
        return code, logs.getvalue()

    def test_normal_stage_report_and_cross_job_rollback_from_observed_restore(self):
        before = copy.deepcopy(self.world.spec)
        status, stdout = self.cli()
        self.assertEqual(status,stage.ship.EXIT_OK,stdout)
        receipt = next(json.loads(line) for line in stdout.splitlines() if line.startswith("{"))
        self.assertEqual(receipt["before_spec_sha256"], self.restore["restored_spec_sha256"])
        self.assertEqual(len(self.world.writes),1)
        after = self.world.writes[-1]
        session = self.archive.binding["preflight"]["component_session_target"]
        self.assertEqual(transition.overlay.apply_commands(stage.contract.set_images(after,receipt["previous_images"]),session),before)
        self.assertNotIn("run_command",stage.contract.spec_images.component_map(after,"services")[transition.overlay.WEB])
        self.assertEqual(stage.contract.spec_images.component_map(after,"jobs")[transition.overlay.JOB]["run_command"],
                         "./rereply rls-migrate -config config.toml")
        self.assertEqual(self.world.probes, [test_stage.ORIGIN + path for _,path,_ in stage.smoke.HEALTH])
        fixture = json.loads(json.dumps(test_stage_fixture.fixture()).replace(test_stage.ORIGIN,self.origin))
        fixture["origin_sha256"] = common.sha256_text(self.origin)
        wire = stage.contract.receipt_bytes(receipt)
        binding = dict(receipt_b64=base64.b64encode(wire).decode(),receipt_sha256=common.sha256_bytes(wire),
            run_id=STAGE_RUN,candidate_sha256=receipt["candidate_sha256"],app_id_sha256=receipt["app_id_sha256"],
            production_origin_sha256=self.archive.f.kit.production["default_ingress_sha256"])
        saved = stage_fixture.import_fixture(json.dumps(fixture),origin=self.origin,control_key=test_stage_fixture.CONTROL,**binding)
        report = test_stage_report.passing_report()
        self.assertEqual(stage_report.bound_report(report,saved,**binding)["passed"],13)
        report["specs"].pop()
        with self.assertRaises(common.ReleaseError):
            stage_report.bound_report(report,saved,**binding)
        result, logs = self.cli("rollback",dict(receipt,before_deployment_sha256="c"*64))
        self.assertEqual(result,stage.ship.EXIT_REFUSED,logs)
        self.assertEqual(len(self.world.writes),1)
        result, logs = self.cli("rollback",receipt)
        self.assertEqual(result,stage.ship.EXIT_OK,logs)
        self.assertEqual(self.world.writes,[after,before])
        self.assertEqual(self.world.spec,before)
        public = "\n".join(line for line in (stdout+logs).splitlines() if not line.startswith("::add-mask::"))
        for private in (self.archive.f.current["app_id"],self.origin,"EV[","postgresql://"):
            self.assertNotIn(private,public)

    def test_ordinary_lane_extra_cluster_and_transition_wrong_owner_or_proof_refuse_writes(self):
        for change in ({"STAGING_TARGET_JSON": json.dumps(self.archive.f.current)}, {"SHIP_DRILL":"e2e-fail"},
                       {"GITHUB_ACTOR_ID":"1"}, {"GITHUB_JOB":"production"}, {"GITHUB_EVENT_PATH":""}):
            with self.subTest(change=list(change)):
                status, logs = self.cli(**change)
                self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
                self.assertEqual(self.world.writes,[])
        for field, value in (("restored_deployment_sha256","a"*64),("restored_spec_sha256","9"*64)):
            with self.subTest(field=field), mock.patch.dict(self.restore,{field:value}):
                status, logs = self.cli()
                self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
                self.assertEqual(self.world.writes,[])
        for changes in ({"inputs": dict(self.event["inputs"], mode="promote")}, {"sender":dict(OWNER,id=2)}):
            self.event_file.write_bytes(common.canonical_file_bytes(dict(self.event,**changes)))
            status, logs = self.cli()
            self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
            self.assertEqual(self.world.writes,[])
        self.event_file.write_bytes(common.canonical_file_bytes(self.event))
        for path, content in self.archive.contents.items():
            with self.subTest(archive=path.split("/")[3]), mock.patch.dict(self.archive.contents, {path:content.replace(b"REREPLY_", b"INVALID_")}):
                status, logs = self.cli()
                self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
                self.assertEqual(self.world.writes,[])
        self.world.spec["services"][0]["run_command"] = "./rereply server"
        status, logs = self.cli()
        self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
        self.assertEqual(self.world.writes,[])

    def test_same_candidate_images_still_require_a_new_migrated_deployment(self):
        images = self.restore["source_images"]
        active = self.world.active
        status, stdout = self.cli(candidate_images=images)
        self.assertEqual(status,stage.ship.EXIT_OK,stdout)
        self.assertNotEqual(self.world.active,active)
        receipt = next(json.loads(line) for line in stdout.splitlines() if line.startswith("{"))
        self.assertNotEqual(receipt["before_spec_sha256"],receipt["after_spec_sha256"])
        self.assertEqual(receipt["previous_images"],receipt["candidate_images"])
        self.assertNotEqual(receipt["before_deployment_sha256"],receipt["candidate_deployment_sha256"])
        status, logs = self.cli("rollback",receipt,candidate_images=images)
        self.assertEqual(status,stage.ship.EXIT_OK,logs)
        self.assertEqual(stage.contract.spec_fingerprint(self.world.spec),receipt["before_spec_sha256"])

    def test_provider_no_new_deployment_for_unchanged_digests_remains_unconfirmed(self):
        f = self.archive.f
        original = f.opener.open.side_effect
        attempts = []
        def unchanged(request,timeout):
            if request.get_method() == "PUT":
                attempts.append("PUT")
                return test_stage.Response(request.full_url,{"app":dict(self.world.app(), default_ingress=self.origin)})
            return original(request,timeout)
        with mock.patch.object(f.opener,"open",side_effect=unchanged):
            status, stdout = self.cli(candidate_images=self.restore["source_images"])
        self.assertEqual(status,stage.ship.EXIT_MANUAL,stdout)
        self.assertEqual(attempts,["PUT"])
        self.assertFalse(any(line.startswith("{") for line in stdout.splitlines()))

    def test_pre_put_inventory_change_or_foreign_active_deployment_refuses(self):
        f = self.archive.f
        original = f.opener.open.side_effect
        clusters_path = "/v2/databases"
        rows = f.responses[clusters_path]["databases"]
        for field in ("extra", "source", "restored", "valkey", "firewall"):
            calls = 0
            def changed(request,timeout):
                nonlocal calls
                path = request.full_url.removeprefix(common.API_ORIGIN)
                if path == clusters_path:
                    calls += 1
                    if calls >= 2:
                        inventory = copy.deepcopy(rows)
                        if field == "extra":
                            inventory.append(dict(inventory[0],id="99999999-9999-4999-8999-999999999999"))
                        if field in ("source","restored","valkey"):
                            identity = {"source":f.current["postgres_id"],"valkey":f.current["valkey_id"],
                                        "restored":f.target["postgres_id"]}[field]
                            next(row for row in inventory if row["id"] == identity)["id"] = "99999999-9999-4999-8999-999999999999"
                        return test_stage.Response(request.full_url,{"databases":inventory})
                if field == "firewall" and calls >= 2 and path == "/v2/databases/" + f.target["postgres_id"] + "/firewall":
                    return test_stage.Response(request.full_url,{"rules":[{"type":"ip_addr","value":"192.0.2.45"}]})
                return original(request,timeout)
            with self.subTest(field=field), mock.patch.object(f.opener,"open",side_effect=changed):
                status, logs = self.cli()
                self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
                self.assertEqual(calls,2)
                self.assertEqual(self.world.writes,[])
        foreign = "99999999-9999-4999-8999-999999999999"
        self.world.active = foreign
        self.world.deployments[foreign] = self.world.deployment(foreign,self.world.spec,"ACTIVE")
        status, logs = self.cli()
        self.assertEqual(status,stage.ship.EXIT_REFUSED,logs)
        self.assertEqual(self.world.writes,[])
