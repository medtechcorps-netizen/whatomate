"""Exercise the reviewed HTTP/receipt paths against an in-memory provider, without credentials."""
import contextlib
import base64
import hashlib
import gzip
import copy
import datetime as dt
import json
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.parse import urlsplit

import seed_job as seed
import seed_job_output as output
from test_stage import World, Response, OLD_ID
from test_stage_contract import IMAGES, APP, PG, VK, receipt as stage_receipt
from test_stage_fixture import setup_state

INSTALL = "88888888-8888-4888-8888-888888888888"
REMOVE = "99999999-9999-4999-8999-999999999999"


class Provider:
    def __init__(self, world):
        self.world = world
        self.sent = []
        self.fail_response = False
        self.log_links = []

    def open(self, request, timeout):
        url = request.full_url
        path = urlsplit(url).path
        world = self.world
        inventory = world.inventory()
        if request.get_method() == "PUT":
            assert path == "/v2/apps/" + APP
            payload = json.loads(request.data)
            assert set(payload) == {"spec", "update_all_source_versions"} and payload["update_all_source_versions"] is False
            self.sent.append(payload["spec"])
            world.spec = payload["spec"]
            prior = world.active
            world.active = (INSTALL, REMOVE)[len(self.sent) - 1]
            world.deployments[world.active] = world.deployment(world.active, world.spec, "ACTIVE")
            world.deployments[world.active].update(previous_deployment_id=prior, cause="App spec updated",
                created_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"))
            if world.active == INSTALL:
                world.deployments[INSTALL]["jobs"].append({"name": seed.NAME, "source_image_digest": seed.WEB})
            if self.fail_response:
                raise TimeoutError
            value = {"app": world.app()}
        elif path == f"/v2/apps/{APP}/deployments/{INSTALL}/components/{seed.NAME}/logs":
            assert urlsplit(url).query == "type=DEPLOY&follow=false"
            assert request.get_header("Authorization").startswith("Bearer ")
            value = {"historic_urls": self.log_links}
        elif path == "/v2/account":
            value = {"account": inventory["account"]}
        elif path == "/v2/apps":
            value = {"apps": inventory["apps"], "meta": {"total": 1}}
        elif path == "/v2/databases":
            value = {"databases": inventory["clusters"]}
        elif path.endswith("/firewall"):
            value = {"rules": inventory["firewalls"][path.split("/")[-2]]}
        elif path == "/v2/apps/" + APP:
            value = {"app": world.app()}
        elif path == "/v2/apps/" + APP + "/deployments":
            value = {"deployments": [{"id": k} for k in world.deployments], "meta": {"total": len(world.deployments)}}
        else:
            assert path.startswith("/v2/apps/" + APP + "/deployments/")
            value = {"deployment": world.deployments[path.split("/")[-1]]}
        return Response(url, value)


class SeedTests(unittest.TestCase):
    def setUp(self):
        self.world = World()
        w = self.world
        self.images = dict(IMAGES, web=seed.WEB)
        self.base = seed.contract.expected_spec(w.target, w.template, self.images)
        for component in self.base["services"] + self.base["jobs"]:
            for env in component["envs"]:
                if env["type"] == "SECRET":
                    env["value"] = "EV[1:ZW5j:b2RlZA==]"
        w.spec = copy.deepcopy(self.base)
        w.deployments[OLD_ID] = w.deployment(OLD_ID, w.spec, "ACTIVE")
        self.provider = Provider(w)
        self.prior_id = seed.common.sha256_text(OLD_ID)
        self.prior = stage_receipt(candidate_images=self.images, candidate_source_sha=seed.SOURCE,
                                   candidate_deployment_sha256=self.prior_id)
        self.enterContext(mock.patch.object(seed, "ORIGINAL_BINDING", seed.original_binding(w.target, self.prior_id)))
        self.enterContext(mock.patch.object(seed, "STAGE_RECEIPT", seed.common.sha256_bytes(seed.contract.receipt_bytes(self.prior))))
        self.surface = seed.Surface(w.target, w.template, w.pins, w.production, self.images, self.prior_id)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rereply-staging"
        self.directory.mkdir()
        self.enterContext(mock.patch.object(seed.setup, "check_private_state"))
        self.runner = seed.setup.Runner()
        self.runner.health = mock.Mock()
        self.op = seed.Installation(self.directory, self.surface, self.runner)
        self.window = {"opens": int(time.time()) - 60, "stop_collection": int(time.time()) + 300, "custody": str(self.directory),
                       "id": "11111111-0000-4000-8000-000000000001"}
        self.reservation = SimpleNamespace(hold=lambda key, phase: contextlib.nullcontext(self.window))

    def client(self, write=False):
        return seed.SeedClient(self.world.target, "synthetic-fixture-not-a-credential",
                     expected_app_id_sha256=self.world.pins["app_id_sha256"], allow_put=write, opener=self.provider)

    def begin(self):
        self.op.prepare(self.client())
        self.op.change("install", self.client(True), self.reservation)

    def test_full_signed_shape_and_inverse(self):
        self.begin()
        candidate = self.provider.sent[0]
        self.assertEqual(candidate["jobs"][:-1], self.base["jobs"])
        self.assertEqual(dict(candidate, jobs=self.base["jobs"]), self.base)
        added = candidate["jobs"][-1]
        self.assertEqual((added["kind"], added["instance_count"], added["run_command"], added["image"]["digest"]),
                         ("POST_DEPLOY", 1, seed.seed_job_frame.COMMAND, seed.WEB))
        self.assertEqual([v["value"] for v in added["envs"]], ["${staging-owner.DATABASE_PRIVATE_URL}", "staging", self.window["id"]])
        self.assertEqual(self.op.result(self.client(), close=True)["result"], "indeterminate")
        self.op.change("remove", self.client(True), self.reservation)
        self.assertEqual(self.provider.sent[1], self.base)
        self.assertEqual(self.op.confirm_cleanup(self.client())["result"], "original-spec-and-health-verified")
        self.runner.health.assert_called_once_with(self.world.target["origin"])
        self.assertEqual(len(self.provider.sent), 2)

    def test_same_app_target_and_encrypted_original_required(self):
        bad = {**self.world.target, "postgres_id": VK}
        with self.assertRaises(seed.setup.Refused):
            seed.verify_original(bad, self.prior_id)
        env = next(e for c in self.world.spec["services"] for e in c["envs"] if e["type"] == "SECRET")
        env["value"] = "REDACTED"
        with self.assertRaisesRegex(seed.setup.Refused, "unreplayable"):
            seed.verify_baseline(self.world.spec, self.world.target, self.world.template, self.images)

    def test_private_target_and_earlier_receipt_bind_every_identity_before_readback(self):
        path = self.directory / "reviewed-receipts.json"
        def use(target=None, data=None):
            path.write_bytes(seed.encoded({"receipt": self.prior if data is None else data}))
            return seed.prior_deployment(target or self.world.target, self.directory, self.runner, path)
        with self.assertRaisesRegex(seed.setup.Refused, "original-staging-receipt-required"):
            seed.prior_deployment(self.world.target, self.directory, self.runner, None)
        self.assertEqual(use(), self.prior_id)
        for key in ("postgres_id", "valkey_id", "vpc_id", "app_id", "origin"):
            with self.subTest(key=key), self.assertRaises(seed.setup.Refused):
                use({**self.world.target, key: INSTALL})
        for key, changed in (("candidate_deployment_sha256", "e"*64), ("run_id", "2345678"),
                             ("candidate_source_sha", "e"*40), ("after_spec_sha256", "e"*64)):
            with self.subTest(key=key), self.assertRaises(seed.setup.Refused):
                use(data={**self.prior, key: changed})
        with self.assertRaisesRegex(seed.setup.Refused, "prior-staging-deployment-changed"):
            self.surface.original({"deployment": INSTALL, "spec": self.base})
        # Even a mutually consistent new receipt and new local deployment cannot adopt a new original.
        forged = {**self.prior, "candidate_deployment_sha256": seed.common.sha256_text(INSTALL)}
        with mock.patch.object(seed, "STAGE_RECEIPT", seed.common.sha256_bytes(seed.contract.receipt_bytes(forged))):
            with self.assertRaisesRegex(seed.setup.Refused, "original-resource-changed"):
                use(data=forged)

    def test_restart_original_cannot_be_replaced_with_new_provider_deployment(self):
        self.op.prepare(self.client())
        self.assertEqual(seed.prior_deployment(self.world.target, self.directory, self.runner, None), self.prior_id)
        baseline = self.op.saved("baseline")
        baseline["original"]["deployment"] = INSTALL
        self.op.path("baseline").write_bytes(seed.encoded(baseline))
        with self.assertRaisesRegex(seed.setup.Refused, "original-baseline-drift"):
            seed.prior_deployment(self.world.target, self.directory, self.runner, None)
        baseline["prior_deployment_sha256"] = seed.common.sha256_text(INSTALL)
        self.op.path("baseline").write_bytes(seed.encoded(baseline))
        with self.assertRaisesRegex(seed.setup.Refused, "original-resource-changed"):
            seed.prior_deployment(self.world.target, self.directory, self.runner, None)

    def test_only_disabled_deploy_on_push_and_job_env_defaults_normalize(self):
        desired = seed.installed(self.base, self.window["id"])
        observed = copy.deepcopy(desired)
        observed["jobs"][-1]["image"]["deploy_on_push"] = {}
        for env in observed["jobs"][-1]["envs"]:
            del env["scope"], env["type"]
        seed.same_spec(observed, desired, "drift")
        observed["jobs"][-1]["image"]["deploy_on_push"] = {"enabled": True}
        with self.assertRaises(seed.setup.Refused):
            seed.same_spec(observed, desired, "drift")

    def test_private_input_and_installation_fences(self):
        self.op.prepare(self.client())
        with self.assertRaisesRegex(seed.setup.Refused, "writer-capability"):
            self.op.change("install", self.client(), self.reservation)
        self.window["stop_collection"] = int(time.time()) - 1
        with self.assertRaisesRegex(seed.setup.Refused, "expired"):
            self.op.change("install", self.client(True), self.reservation)
        self.window["stop_collection"] += 1000
        self.world.inventory_hook = lambda w: None
        self.world.updated = "2026-10-07T12:00:01Z"
        with self.assertRaisesRegex(seed.setup.Refused, "baseline-changed"):
            self.op.change("install", self.client(True), self.reservation)
        self.assertEqual(self.provider.sent, [])

    def test_timeout_consumes_persistent_intent_and_read_only_reconciliation(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.op.change("install", self.client(True), self.reservation)
        self.assertTrue(self.op.path("install-intent").exists())
        self.assertFalse(self.op.path("install-ack").exists())
        with self.assertRaises((OSError, seed.setup.Refused)):
            self.op.change("install", self.client(True), self.reservation)
        self.assertEqual(len(self.provider.sent), 1)

    def test_cleanup_after_failed_deployment_with_original_active(self):
        self.begin()
        self.world.active = OLD_ID
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        self.assertEqual(self.op.result(self.client(), close=True)["result"], "indeterminate")
        self.op.change("remove", self.client(True), self.reservation)
        self.op.confirm_cleanup(self.client())
        self.assertEqual(self.provider.sent[-1], self.base)

    def test_restart_after_lost_install_and_remove_responses(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        for phase in ("install", "remove"):
            with self.assertRaises(seed.common.AmbiguousMutation):
                self.op.change(phase, self.client(True), self.reservation)
            self.op = seed.Installation(self.directory, self.surface, self.runner)
            self.assertFalse(self.op.path(phase+"-ack").exists())
            self.op.reconcile(phase, self.client(), self.reservation)
            self.assertEqual(self.op.saved(phase+"-readback")["evidence"], "provider-deployment-history")
            if phase == "install":
                self.op.result(self.client(), close=True)
        self.assertEqual(len(self.provider.sent), 2)
        self.op.confirm_cleanup(self.client())

    def test_restart_before_indivisible_intent_can_prepare_install_or_cleanup(self):
        self.op.prepare(self.client())
        for phase in ("install", "remove"):
            publish = self.op.publish
            def crash(name, record):
                if name == phase + "-intent":
                    raise InterruptedError
                publish(name, record)
            with mock.patch.object(self.op, "publish", side_effect=crash), self.assertRaises(InterruptedError):
                self.op.change(phase, self.client(True), self.reservation)
            self.assertFalse(self.op.path(phase + "-intent").exists())
            self.op = seed.Installation(self.directory, self.surface, self.runner)
            self.op.change(phase, self.client(True), self.reservation)
            if phase == "install":
                self.op.result(self.client(), close=True)
        self.op.confirm_cleanup(self.client())
        self.assertEqual(len(self.provider.sent), 2)

    def test_install_deadline_checked_after_history_and_at_final_transport(self):
        self.op.prepare(self.client())
        for edge in ("history", "intent"):
            now = [self.window["opens"]+1]
            client = self.client(True)
            owner, operation = (client, "history") if edge == "history" else (self.op, "publish")
            original = getattr(owner, operation)
            def advance(*args):
                result = original(*args)
                now[0] = self.window["stop_collection"]
                return result
            with mock.patch.object(seed.time, "time", side_effect=lambda: now[0]), mock.patch.object(owner, operation, side_effect=advance):
                with self.assertRaisesRegex(seed.setup.Refused, "expired"):
                    self.op.change("install", client, self.reservation)
            self.assertEqual(self.provider.sent, [])
            self.assertEqual(self.op.path("install-intent").exists(), edge == "intent")

    def test_stale_put_reply_cannot_poison_actual_fresh_removal(self):
        self.begin()
        self.op.result(self.client(), close=True)
        client = self.client(True)
        send = client.send_once
        def stale(*args):
            response = send(*args)
            response["app"]["active_deployment"]["id"] = OLD_ID
            return response
        with mock.patch.object(client, "send_once", side_effect=stale), self.assertRaisesRegex(seed.setup.Refused, "ambiguous"):
            self.op.change("remove", client, self.reservation)
        self.assertFalse(self.op.path("remove-ack").exists())
        op = seed.Installation(self.directory, self.surface, self.runner)
        self.assertEqual(op.reconcile("remove", self.client(), self.reservation)["to"], REMOVE)
        op.confirm_cleanup(self.client())
        self.assertEqual(len(self.provider.sent), 2)

    def test_restart_unknown_lineage_two_matches_or_absent_stays_incident(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.op.change("install", self.client(True), self.reservation)
        op = seed.Installation(self.directory, self.surface, self.runner)
        good = copy.deepcopy(self.world.deployments[INSTALL])
        for mode in ("absent", "second", "clone", "wrong-prior", "mismatched-spec", "preexisting"):
            with self.subTest(mode=mode):
                self.world.deployments.pop(REMOVE, None)
                self.world.deployments[INSTALL] = copy.deepcopy(good)
                if mode == "absent":
                    del self.world.deployments[INSTALL]
                elif mode == "second":
                    self.world.deployments[REMOVE] = dict(good, id=REMOVE)
                elif mode == "clone":
                    self.world.deployments[INSTALL]["cloned_from"] = OLD_ID
                elif mode == "wrong-prior":
                    self.world.deployments[INSTALL]["previous_deployment_id"] = PG
                elif mode == "mismatched-spec":
                    self.world.deployments[INSTALL]["spec"]["jobs"][-1]["run_command"] += " extra"
                else:
                    self.world.deployments[INSTALL]["created_at"] = "1980-01-01T00:00:00Z"
                with self.assertRaises(seed.setup.Refused):
                    op.reconcile("install", self.client(), self.reservation)
                self.assertFalse(op.path("install-ack").exists())
                self.assertEqual(op.saved("install-incident")["status"], "cleanup-pending-owner-reconciliation")
        self.assertEqual(len(self.provider.sent), 1)

    def test_changed_failed_deployment_cannot_authorize_cleanup(self):
        self.begin()
        self.world.active = OLD_ID
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        self.world.deployments[INSTALL]["spec"]["jobs"][-1]["kind"] = "SCHEDULED"
        with self.assertRaisesRegex(seed.setup.Refused, "failed-install-drift"):
            self.op.result(self.client(), close=True)
        self.assertEqual(len(self.provider.sent), 1)

    def test_verified_provider_return_needs_no_second_submission(self):
        self.begin()
        self.world.active = OLD_ID
        self.world.spec = copy.deepcopy(self.base)
        with self.assertRaisesRegex(seed.setup.Refused, "not-terminal"):
            self.op.confirm_provider_return(self.client(), self.reservation)
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        receipt = self.op.confirm_provider_return(self.client(), self.reservation)
        self.assertEqual(receipt["result"], "provider-return-original-and-health-verified")
        with self.assertRaisesRegex(seed.setup.Refused, "installation-already-closed"):
            self.op.change("remove", self.client(True), self.reservation)
        self.assertEqual(len(self.provider.sent), 1)

    def test_lost_install_ack_then_provider_restores_original_can_close_without_put(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.op.change("install", self.client(True), self.reservation)
        self.world.active, self.world.spec = OLD_ID, copy.deepcopy(self.base)
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        restarted = seed.Installation(self.directory, self.surface, self.runner)
        self.world.deployments[REMOVE] = dict(self.world.deployments[INSTALL], id=REMOVE)
        with self.assertRaisesRegex(seed.setup.Refused, "no-unique-new-deployment"):
            restarted.reconcile("install", self.client(), self.reservation)
        del self.world.deployments[REMOVE]
        self.world.spec["jobs"][0]["run_command"] = "changed"
        with self.assertRaisesRegex(seed.setup.Refused, "failed-desired-spec-drift"):
            restarted.reconcile("install", self.client(), self.reservation)
        self.world.spec = copy.deepcopy(self.base)
        self.assertEqual(restarted.reconcile("install", self.client(), self.reservation)["to"], INSTALL)
        self.assertTrue(restarted.saved("install-readback")["original_already_returned"])
        restarted.confirm_provider_return(self.client(), self.reservation)
        self.assertEqual(restarted.saved("cleanup")["result"],"provider-return-original-and-health-verified")
        self.assertEqual(len(self.provider.sent),1)

    def test_cleanup_requires_actual_accepted_deployment_and_healthy_return(self):
        self.begin()
        self.op.result(self.client(), close=True)
        self.window["id"] = REMOVE
        with self.assertRaisesRegex(seed.setup.Refused, "reservation-changed"):
            self.op.change("remove", self.client(True), self.reservation)
        self.window["id"] = self.op.saved("install-intent")["window"]["id"]
        self.op.change("remove", self.client(True), self.reservation)
        self.runner.health.side_effect = seed.setup.Refused("synthetic-probe")
        with self.assertRaisesRegex(seed.setup.Refused, "synthetic-probe"):
            self.op.confirm_cleanup(self.client())
        self.assertFalse(self.op.path("cleanup").exists())

    def process(self, platform=1):
        payload = {"version": 1, "purpose": "seed_diagnostic", "diagnostic_only": True,
                   "writes": False, "complete_visibility": True, "session_before_after_match": True, "session_disposed": True,
                   "permissions": {"expected_count": 141, "missing": [], "state": "clear"},
                   "reseller": {**dict.fromkeys(output.COUNTS, 0), output.COUNTS[0]: platform,
                                "state": "clear" if platform == 1 else "conflict"}}
        return seed.encoded(payload)+b"\n"

    def archive(self, platform=1):
        raw = self.process(platform)
        prefix = (self.world.deployments[INSTALL]["created_at"]+" REREPLY_SEED_V1 "+self.window["id"]+" "+f"{platform:032x} ").encode()
        content = base64.b64encode(raw)
        chunks = [content[i:i+512] for i in range(0,len(content),512)]
        rows = [prefix+b"DATA "+str(i).encode()+b" "+chunk+b"\n" for i,chunk in enumerate(chunks)]
        rows.append(prefix+f"OK {len(chunks)} {len(raw)} ".encode()+hashlib.sha256(raw).hexdigest().encode()+b"\n")
        return b"".join(rows)

    def enable_archive(self):
        self.provider.log_links = ["https://"+seed.seed_job_archive.HOST+"/a/b/c/d?test=1"]

    def test_closed_output_and_execution_provenance(self):
        self.begin()
        self.enable_archive()
        entry = self.world.deployments[INSTALL]
        saved = entry["jobs"][-1]
        for field, value in (("name","rereply-other"), ("source_image_digest","sha256:"+"f"*64)):
            with self.subTest(field=field), mock.patch.dict(saved, {field:value}):
                self.assertIsNone(self.op.result(self.client()))
        with mock.patch.object(seed.seed_job_archive, "download", return_value=(b"2026-11-29T00:00:00Z fake REREPLY_SEED_V1 x\n","identity")):
            self.assertEqual(self.op.result(self.client(), close=True)["result"], "indeterminate")
        self.assertNotIn("counts", self.op.saved("result"))

    def test_first_verified_aggregate_wins_across_process_receipt_publication(self):
        self.begin()
        self.enable_archive()
        barrier = threading.Barrier(2)
        local = threading.local()
        def fetch(*args):
            barrier.wait(timeout=5)
            return self.archive(local.platform), "identity"
        def collect(platform):
            local.platform = platform
            return self.op.result(self.client())
        with mock.patch.object(seed.seed_job_archive,"download",side_effect=fetch), ThreadPoolExecutor(max_workers=2) as pool:
            left, right = list(pool.map(collect, (1,2)))
        self.assertEqual(left,right)
        self.assertEqual(left["evidence"], "successful-database-child-exit")
        self.assertIn(left["counts"]["reseller"][output.COUNTS[0]], (1,2))
        self.op.change("remove", self.client(True), self.reservation)
        self.op.confirm_cleanup(self.client())
        resumed = seed.Installation(self.directory,self.surface,self.runner)
        self.assertEqual(resumed.result(self.client()),left)

    def test_verified_archived_child_can_survive_failed_installation(self):
        self.begin()
        self.enable_archive()
        self.world.active = OLD_ID
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        archive = self.archive(2)
        blob = gzip.compress(archive)
        with mock.patch.object(seed.seed_job_archive.http.client, "HTTPSConnection") as factory:
            con = factory.return_value
            body = con.getresponse.return_value
            body.status = 200
            body.getheaders.return_value = [("Content-Encoding","gzip"),("Content-Length",str(len(blob)))]
            body.read1.side_effect = io.BytesIO(blob).read
            result = self.op.result(self.client())
            con.request.assert_called_once_with("GET","/a/b/c/d?test=1",headers={"Accept-Encoding":"identity"})
        self.assertEqual(result["evidence"], "successful-database-child-exit")
        self.assertEqual(result["counts"]["reseller"]["state"], "conflict")
        self.assertEqual(result["payload_sha256"], hashlib.sha256(self.process(2)).hexdigest())
        self.assertNotIn("historic_urls", str(result))
        self.op.change("remove", self.client(True), self.reservation)
        self.op.confirm_cleanup(self.client())

    def test_runtime_image_drift_during_read_discards_complete_frame(self):
        self.begin()
        self.enable_archive()
        def read(*args):
            self.world.deployments[INSTALL]["jobs"][-1]["source_image_digest"] = "sha256:"+"f"*64
            return self.archive(), "identity"
        with mock.patch.object(seed.seed_job_archive, "download", side_effect=read):
            result = self.op.result(self.client(), close=True)
        self.assertEqual(result["result"], "indeterminate")
        self.assertNotIn("counts", result)

    def test_provider_return_before_or_during_archive_keeps_genuine_read(self):
        for return_during in (False, True):
            with self.subTest(return_during=return_during):
                temp=self.enterContext(tempfile.TemporaryDirectory())
                directory=Path(temp)/"rereply-staging"
                directory.mkdir()
                self.op=seed.Installation(directory,self.surface,self.runner)
                self.window["custody"]=str(directory)
                self.world.active, self.world.spec=OLD_ID,copy.deepcopy(self.base)
                self.world.deployments={OLD_ID:self.world.deployment(OLD_ID,self.base,"ACTIVE")}
                self.provider.sent.clear()
                self.begin()
                self.enable_archive()
                self.world.deployments[INSTALL]["phase"]="ERROR" if not return_during else "ACTIVE"
                def returned():
                    self.world.active,self.world.spec=OLD_ID,copy.deepcopy(self.base)
                    self.world.deployments[INSTALL]["phase"]="ERROR"
                if not return_during:
                    returned()
                def fetch(*args):
                    returned()
                    return self.archive(2),"identity"
                with mock.patch.object(seed.seed_job_archive,"download",side_effect=fetch):
                    if return_during:
                        self.assertEqual(self.op.result(self.client())["result"],"verified")
                    self.op.confirm_provider_return(self.client(),self.reservation)
                self.assertEqual(self.op.require_result_closed()["result"],"verified")
                self.assertEqual(self.op.saved("cleanup")["result"],"provider-return-original-and-health-verified")
                self.assertEqual(len(self.provider.sent),1)

    def test_no_archive_before_deadline_and_expiry(self):
        self.begin()
        self.assertIsNone(self.op.result(self.client()))
        with mock.patch.object(seed.time,"time",return_value=self.window["stop_collection"]):
            self.assertEqual(self.op.result(self.client())["result"],"indeterminate")
        self.assertEqual(self.provider.sent,[seed.installed(self.base,self.window["id"])])

    def test_empty_archive_crossing_deadline_closes_slot_in_same_call(self):
        self.begin()
        current = [self.window["stop_collection"]-1]
        def empty(*args):
            current[0] = self.window["stop_collection"]
            return {"historic_urls":[]}
        client = self.client()
        with mock.patch.object(seed.time,"time",side_effect=lambda:current[0]),mock.patch.object(client,"component_archives",side_effect=empty):
            outcome = self.op.result(client)
        self.assertEqual(outcome["result"],"indeterminate")

    def test_storage_deadline_applies_when_acceptance_enters_transaction(self):
        self.begin()
        self.enable_archive()
        original = self.op.store_result
        def at_past_deadline(candidate, fallback, deadline):
            self.assertEqual(candidate["result"], "verified")
            return original(candidate, fallback, int(time.time())-1)
        with mock.patch.object(self.op, "store_result", side_effect=at_past_deadline), mock.patch.object(
                seed.seed_job_archive,"download",return_value=(self.archive(),"identity")):
            result = self.op.result(self.client())
        self.assertEqual(result["result"], "indeterminate")

    def test_persisted_verified_result_rechecks_nested_grammar(self):
        self.begin()
        self.enable_archive()
        with mock.patch.object(seed.seed_job_archive,"download",return_value=(self.archive(),"identity")):
            accepted = self.op.result(self.client())
        for path, value in ((("permissions", "missing_count"), True), (("permissions", "expected_count"), 140),
                            (("reseller", output.COUNTS[0]), -1), (("reseller", "state"), "drift"),
                            (("validated_payload_sha256",), "truncated")):
            edited = copy.deepcopy(accepted)
            target = edited["counts"]
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.op.result_db() as db:
                db.execute("UPDATE result SET payload=? WHERE slot=1", (seed.encoded(edited),))
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.op.require_result_closed()

    def test_operator_cli_uses_canonical_marker_and_ordinary_one_put_clients(self):
        self.exercise_operator_cli(self.directory)

    def test_operator_cli_accepts_separate_owner_only_doctl_directory(self):
        config_directory = self.directory.parent / "credential" / "rereply-staging"
        config_directory.mkdir(parents=True)
        self.exercise_operator_cli(config_directory)
        self.assertEqual([path.name for path in config_directory.iterdir()], ["doctl.yaml"])

    def test_operator_cli_refuses_separate_config_with_extra_acl_before_client(self):
        config_directory = self.directory.parent / "credential" / "rereply-staging"
        config_directory.mkdir(parents=True)
        config = config_directory / "doctl.yaml"
        config.write_bytes(b"synthetic")
        target = self.directory / "target.json"
        target.write_bytes(seed.encoded(self.world.target))
        def check(path, runner):
            if path == config:
                raise seed.setup.Refused("private-state-access")
        with mock.patch.object(seed.setup, "check_private_state", side_effect=check) as checks, \
             mock.patch.object(seed, "SeedClient") as client, mock.patch.object(seed.setup, "parse_doctl_config") as parse, \
             mock.patch.dict(seed.os.environ, {}, clear=True), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(seed.main(["inspect", "--config", str(config), "--target", str(target)]), 1)
            self.assertEqual([args.args[0] for args in checks.call_args_list], [target, config])
            parse.assert_not_called()
            client.assert_not_called()
        self.assertFalse(self.op.path("baseline").exists())

    def exercise_operator_cli(self, config_directory):
        state = setup_state()
        private = self.directory / "private.json"
        config = config_directory / "doctl.yaml"
        target = self.directory / "target.json"
        private.write_bytes(seed.encoded(state))
        target.write_bytes(seed.encoded(self.world.target))
        config.write_text("context: rereply-staging\nauth-contexts:\n  rereply-staging: fixture-credential-only-xxxxxxxx\n")
        real_decode = seed.setup.object_json
        tracked_pins = (self.runner.root / "release/deployment/ship-target-staging.json").read_bytes()
        self.enterContext(mock.patch.object(seed.setup, "object_json", side_effect=lambda raw:
                                            self.world.pins if raw == tracked_pins else real_decode(raw)))
        self.runner.release_idle, self.runner.ci = mock.Mock(), mock.Mock()
        self.runner.git = mock.Mock(side_effect=lambda *args: "" if args[0]=="status" else "a"*40)
        self.enterContext(mock.patch.object(seed.reset, "Runner", return_value=self.runner))
        self.enterContext(mock.patch.object(seed.setup, "Runner", return_value=self.runner))
        self.enterContext(mock.patch.object(seed, "verify_subject", return_value=self.images))
        self.enterContext(mock.patch.dict(seed.os.environ, {}, clear=True))
        client = seed.SeedClient
        self.enterContext(mock.patch.object(seed, "SeedClient", side_effect=lambda *a, **kw: client(*a, **kw, opener=self.provider)))
        stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        prior = self.directory.parent / "staging-receipts.json"
        prior.write_bytes(seed.encoded({"receipt": self.prior}))
        self.assertEqual(seed.main(["inspect", "--config", str(config), "--target", str(target),
                                    "--stage-receipts", str(prior)]), 0)
        prior.unlink()  # The protected baseline is sufficient for restart, cleanup and offline report.
        self.assertTrue(self.op.path("baseline").is_file())
        args = ["--config", str(config), "--target", str(target), "--private-file", str(private),
                "--window-id", self.window["id"]]
        def run(command, *extras):
            return seed.main([command, *args, "--confirm-maintenance-window", *extras])
        def report():
            calls = self.runner.release_idle.call_count
            with mock.patch.object(seed,"SeedClient",side_effect=AssertionError("report must not create a provider client")):
                self.assertEqual(seed.main(["report","--private-file",str(private),"--window-id",self.window["id"]]),0)
            self.assertEqual(self.runner.release_idle.call_count,calls)
            return json.loads(stdout.getvalue().splitlines()[-1])
        self.assertEqual(seed.main(["install", *args]), 1)
        self.assertEqual(run("reserve", "--stop-collection", str(self.window["stop_collection"])), 0)
        self.assertEqual(report(),{"result":"not-started","cleanup":"no-update-issued"})
        self.assertFalse(self.op.path("result").with_suffix(".sqlite").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], "seed:"+self.window["id"])
        self.assertEqual(run("install"), 0)
        self.assertEqual(run("observe"), 0)
        self.assertIn("staging seed collection pending",stdout.getvalue())
        self.assertEqual(report(),{"result":"pending","cleanup":"pending"})
        self.assertEqual(run("close-observation"), 0)
        self.assertEqual(report(),{"result":"indeterminate","cleanup":"pending"})
        altered = json.loads(private.read_bytes())
        altered["extra"] = "unrelated change"
        prior = private.read_bytes()
        private.write_bytes(seed.encoded(altered))
        self.assertEqual(run("remove"), 1)
        self.assertEqual(len(self.provider.sent), 1)
        private.write_bytes(prior)
        self.assertEqual(run("remove"), 0)
        self.assertEqual(run("finish"), 0)
        self.assertEqual(run("finish"), 0)
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertEqual(report(),{"result":"indeterminate","cleanup":"original-spec-and-health-verified"})
        tampered=self.op.saved("cleanup")
        tampered["deployment_sha256"]="e"*64
        self.op.path("cleanup").write_bytes(seed.encoded(tampered))
        self.assertEqual(seed.main(["report","--private-file",str(private),"--window-id",self.window["id"]]),1)
        self.assertEqual(self.provider.sent, [seed.installed(self.base, self.window["id"]), self.base])
        self.assertEqual(self.runner.ci.call_count, 2)

    def test_local_report_returns_only_revalidated_counts_after_cleanup(self):
        private=self.directory/"canonical.json"
        private.write_bytes(seed.encoded(setup_state()))
        self.runner.release_idle=mock.Mock()
        self.runner.git=mock.Mock(side_effect=lambda *args: "" if args[0]=="status" else "a"*40)
        decode=seed.setup.object_json
        pinned=(self.runner.root/"release/deployment/ship-target-staging.json").read_bytes()
        self.enterContext(mock.patch.object(seed.setup,"object_json",side_effect=lambda raw:self.world.pins if raw==pinned else decode(raw)))
        owner=seed.seed_job_owner.OwnerWindow(self.op,private,self.window["id"],True)
        owner.execute("reserve",self.client(),self.window["stop_collection"])
        owner.execute("install",self.client(True))
        self.enable_archive()
        with mock.patch.object(seed.seed_job_archive,"download",return_value=(self.archive(2),"identity")):
            accepted=owner.execute("observe",self.client())
        owner.execute("remove",self.client(True))
        owner.execute("finish",self.client())
        with mock.patch.object(self.runner,"release_idle",side_effect=AssertionError):
            result=seed.owner_report(self.runner,private,self.window["id"])
        self.assertEqual(result,{"result":"verified","permissions":accepted["counts"]["permissions"],
            "reseller":accepted["counts"]["reseller"],"cleanup":"original-spec-and-health-verified"})
        with self.assertRaises(seed.setup.Refused):
            seed.owner_report(self.runner,private,REMOVE)

    def test_unissued_owner_cancellation_after_reserve_and_expiry(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        self.runner.release_idle = mock.Mock()
        for expired in (False, True):
            with self.subTest(expired=expired):
                for name in ("baseline", "owner", "cleanup"):
                    self.op.path(name).unlink(missing_ok=True)
                private.write_bytes(seed.encoded(state))
                owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
                owner.execute("reserve", self.client(), self.window["stop_collection"])
                clock = self.window["stop_collection"] + 1 if expired else self.window["opens"] + 65
                with mock.patch.object(seed.time, "time", return_value=clock):
                    owner.execute("cancel-before-install", self.client())
                    owner.execute("cancel-before-install", self.client())
                self.assertEqual(self.op.saved("cleanup")["result"], "no-submission-original-and-health-verified")
                self.assertEqual(json.loads(private.read_bytes()), state)
                self.assertEqual(self.provider.sent, [])

    def test_lost_install_reply_cannot_cancel_as_unused(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        owner.execute("reserve", self.client(), self.window["stop_collection"])
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            owner.execute("install", self.client(True))
        self.assertFalse(self.op.path("install-unsent").exists())
        with self.assertRaisesRegex(seed.setup.Refused, "may-have-been-submitted"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], owner.marker)
        self.assertEqual(len(self.provider.sent), 1)

    def reserve_then_expire_before_send(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        self.runner.git = mock.Mock(side_effect=lambda *args: "" if args[0] == "status" else "a" * 40)
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        owner.execute("reserve", self.client(), self.window["stop_collection"])
        publish = self.op.publish
        clock = [self.window["opens"] + 65]

        def expire_after_intent(name, value):
            publish(name, value)
            if name == "install-intent":
                clock[0] = self.window["stop_collection"]

        with mock.patch.object(self.op, "publish", side_effect=expire_after_intent), \
             mock.patch.object(seed.time, "time", side_effect=lambda: clock[0]), \
             self.assertRaisesRegex(seed.setup.Refused, "expired"):
            owner.execute("install", self.client(True))
        self.assertEqual(self.provider.sent, [])
        self.assertTrue(self.op.path("install-intent").is_file())
        return state, private, owner

    def test_cancel_install_that_expired_before_network(self):
        state, private, owner = self.reserve_then_expire_before_send()
        with self.assertRaisesRegex(seed.setup.Refused, "refused-before-send"):
            owner.execute("recover-install", self.client())
        owner.execute("cancel-before-install", self.client())
        owner.execute("cancel-before-install", self.client())
        self.assertEqual(self.op.saved("cleanup")["result"], "no-submission-original-and-health-verified")
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertEqual(self.provider.sent, [])
        decode = seed.setup.object_json
        pinned = (self.runner.root / "release/deployment/ship-target-staging.json").read_bytes()
        with mock.patch.object(seed.setup, "object_json", side_effect=lambda raw: self.world.pins if raw == pinned else decode(raw)):
            self.assertEqual(seed.owner_report(self.runner, private, self.window["id"]),
                             {"result": "not-started", "cleanup": "no-submission-original-and-health-verified"})

    def test_missing_partial_or_contradictory_unsent_evidence_keeps_reservation(self):
        _, private, owner = self.reserve_then_expire_before_send()
        proof = self.op.path("install-unsent")
        complete = proof.read_bytes()
        proof.unlink()
        with self.assertRaisesRegex(seed.setup.Refused, "may-have-been-submitted"):
            owner.execute("cancel-before-install", self.client())
        for damaged in (b"{}", complete[:12], seed.encoded({"intent_sha256": "0" * 64})):
            with self.subTest(damaged=damaged):
                proof.write_bytes(damaged)
                with self.assertRaises((seed.setup.Refused, seed.common.ReleaseError)):
                    owner.execute("cancel-before-install", self.client())
                self.assertFalse(self.op.path("cleanup").exists())
        proof.write_bytes(complete)
        self.op.publish("install-ack", {})
        with self.assertRaisesRegex(seed.setup.Refused, "may-have-been-submitted"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], owner.marker)

    def test_unsent_readback_rejects_unrelated_history_even_when_original_is_active(self):
        _, private, owner = self.reserve_then_expire_before_send()
        def change_history(origin):
            self.world.deployments[REMOVE] = self.world.deployment(REMOVE, self.world.spec, "CANCELED")
        self.runner.health.side_effect = change_history
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], owner.marker)
        self.assertEqual(self.provider.sent, [])

    def test_interrupted_owner_registration_can_close_exact_unmarked_state(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        with mock.patch.object(seed.setup, "save_private", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            owner.execute("reserve", self.client(), self.window["stop_collection"])
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertTrue(self.op.path("owner").exists())
        with mock.patch.object(seed.time, "time", return_value=self.window["stop_collection"]+1):
            private.write_bytes(seed.encoded(dict(state, pending_operation="other")))
            with self.assertRaisesRegex(seed.setup.Refused, "owner-marker-lost"):
                owner.execute("cancel-before-install", self.client())
            private.write_bytes(seed.encoded(dict(state, extra="drift")))
            with self.assertRaisesRegex(seed.setup.Refused, "unmarked-original-drift"):
                owner.execute("cancel-before-install", self.client())
            private.write_bytes(seed.encoded(state))
            owner.execute("cancel-before-install", self.client())
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertEqual(self.provider.sent, [])

    def test_registered_operator_must_survive_cleanup_or_unused_cancellation(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        owner.execute("reserve", self.client(), self.window["stop_collection"])
        with mock.patch.object(self.runner, "git", return_value="f"*40), self.assertRaisesRegex(seed.setup.Refused, "registered-operator-changed"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
