"""Protected restore archive reader tests with local provider fixtures."""
import copy
from datetime import datetime, timezone
from email.message import Message
import gzip
import json
import unittest
from unittest import mock

import test_restore_preflight as prior
import stage_restore_overlay as overlay
import stage_restore_session_logs as logs

NEW = "a4b298de-ca19-4c02-962a-c381df466ac7"
CREATED = "2026-11-27T14:00:00.000000001Z"
STAMP = "2026-11-27T14:01:00.000000001Z"


class SessionArchiveTests(unittest.TestCase):
    def setUp(self):
        f = self.f = prior.PreflightTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        receipt = f.run_preflight()
        self.app = f.responses["/v2/apps/" + prior.APP]["app"]
        self.spec = copy.deepcopy(self.app["spec"])
        for row in self.spec["databases"]:
            row["cluster_name"] = f.target["postgres_name"]
        self.app.update(spec=self.spec, active_deployment={"id": NEW, "phase": "ACTIVE"})
        self.prefix = "/v2/apps/" + prior.APP + "/deployments/" + NEW
        self.dep = copy.deepcopy(f.responses["/v2/apps/" + prior.APP + "/deployments/" + prior.DEPLOY]["deployment"])
        self.dep.update(id=NEW, created_at=CREATED, phase_last_updated_at="2026-11-27T14:02:00Z",
                        spec=self.spec, services=[{"name": logs.WEB}])
        f.responses[self.prefix] = {"deployment": self.dep}
        self.binding = {"schema_version": 1, "fingerprints": f.record, "preflight": receipt,
                        "restored_deployment_sha256": logs.common.sha256_text(NEW),
                        "restored_spec_sha256": logs.contract.spec_fingerprint(self.spec)}
        self.contents = {}
        for name, kind in logs.KINDS.items():
            location = f"/app/deployment/{name}/archive?fixture=private-value"
            self.manifest(name)["historic_urls"] = ["https://" + logs.ARCHIVE_HOST + location]
            row = {"schema_version": 1, "component": name, "protected_preflight_sha256": f.pin,
                   "restored_private_endpoint_sha256": f.record["restored_private_endpoint_sha256"],
                   "database": "rereply", "postgres_major": 17, "verified_current_and_session_users": logs.SLOTS[name]}
            self.contents[location] = (STAMP + " " + json.dumps(row) + "\n").encode()
        self.attest = mock.Mock(side_effect=lambda images, source: source)
        f.calls.clear()

    def manifest(self, name):
        path = self.prefix + "/components/" + name + "/logs?type=" + logs.KINDS[name] + "&follow=false"
        return self.f.responses.setdefault(path, {})

    def collect(self, *, pin=None, fetch=None):
        f = self.f
        return logs.verify(dict(f.env), self.binding, pin or logs.common.sha256_value(self.binding),
                           f.kit.staging_pins, f.kit.production, f.kit.template, opener=f.opener,
                           fetch=fetch or self.contents.__getitem__, attest=self.attest,
                           now=lambda: datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc))

    def test_both_scoped_archives_and_two_independent_inventory_reads(self):
        result = self.collect()
        self.attest.assert_called_once_with(logs.contract.image_set(self.spec), prior.SOURCE)
        self.assertEqual(len(self.f.calls), 18)
        self.assertEqual(len([path for verb, path in self.f.calls if "/components/" in path]), 2)
        self.assertEqual(result["archived_component_observations"][1]["reported_current_and_session_users"], logs.SLOTS[logs.JOB])
        self.assertFalse(result["effective_database_users_verified"])
        self.assertEqual(result["provider_writes"], 0)
        for value in (prior.SECRET, prior.APP, NEW, prior.RESTORED, "fixture=private-value", "postgresql://"):
            self.assertNotIn(value, json.dumps(result))

    def use_component_commands(self):
        self.binding["schema_version"] = 2
        for group, name, command in (("services", logs.WEB, "staging-restore-web"),
                                     ("jobs", logs.JOB, "staging-restore-pre-deploy")):
            component, = [row for row in self.spec[group] if row["name"] == name]
            component["run_command"] = (f"./rereply {command} -restored-endpoint-sha256 "
                f"{self.f.record['restored_private_endpoint_sha256']} -protected-preflight-sha256 {self.f.pin}")
            path, = [key for key in self.contents if name in key]
            timestamp, payload = self.contents[path].split(b" ", 1)
            row = json.loads(payload)
            ordered = {k:row[k] for k in ("schema_version", "component", "protected_preflight_sha256",
                       "restored_private_endpoint_sha256", "database", "postgres_major")}
            ordered["verified_current_and_session_users"] = dict(sorted(row["verified_current_and_session_users"].items()))
            self.contents[path] = (timestamp + b" REREPLY_STAGING_RESTORE_SESSION_V1 " +
                                   json.dumps(ordered, separators=(",", ":")).encode() + b"\n")
        self.binding["restored_spec_sha256"] = logs.contract.spec_fingerprint(self.spec)

    def test_framed_sessions_require_both_deployed_commands_and_both_exact_records(self):
        self.use_component_commands()
        result = self.collect()
        self.assertTrue(result["effective_database_users_verified"])
        self.assertEqual(result["schema_version"], 2)
        self.assertEqual(result["provider_writes"], 0)
        self.assertEqual(result["attested_images"], logs.contract.image_set(self.spec))
        for row in result["archived_component_observations"]:
            self.assertEqual(row["reported_current_and_session_users"], logs.SLOTS[row["component"]])
            path, = [key for key in self.contents if row["component"] in key]
            frame = self.contents[path].split(b" ", 1)[1]
            self.assertEqual(row["framed_record_sha256"], logs.common.sha256_bytes(frame))

    def test_fresh_owner_dispatch_authenticates_completed_preflight_before_both_archive_reads(self):
        self.use_component_commands()
        proof, pin = self.f.record, self.f.pin
        receipt = self.binding["preflight"]
        initial, current = receipt["run_id"], "48484848"
        owner = {"id":32,"type":"User","login":logs.common.APPROVER_LOGIN}
        repo = {"id":logs.history.record_transport.REPOSITORY_ID,"full_name":logs.common.REPOSITORY,"owner":owner}
        run = {"id":int(initial),"repository":repo,"head_repository":repo,"actor":owner,"triggering_actor":owner,
               "head_sha":proof["source_sha"],"path":logs.common.SHIP_WORKFLOW_PATH,"head_branch":"main","run_attempt":1,
               "event":"workflow_dispatch","status":"completed","conclusion":"success","updated_at":"2026-11-27T12:03:00Z","workflow_id":43}
        job = {"id":89,"run_id":int(initial),"run_attempt":1,"head_sha":run["head_sha"],"name":"Release staging",
               "status":"completed","conclusion":"success","steps":[{"name":"Verify and deploy staging","status":"completed","conclusion":"success"}]}
        roles = logs.common.canonical_payload_bytes(receipt)
        frame = (b"2026-11-27T12:02:03.12345Z " + logs.history.PREFIX + logs.common.sha256_value(receipt).encode() + b" " + roles + b"\n")
        observation = {"preflight_run_id":initial,"restored_deployment_sha256":self.binding["restored_deployment_sha256"],
                       "restored_spec_sha256":self.binding["restored_spec_sha256"]}
        env = dict(self.f.env, GITHUB_RUN_ID=current, GITHUB_ACTOR=owner["login"], GITHUB_TRIGGERING_ACTOR=owner["login"],
                   GITHUB_REPOSITORY_OWNER=owner["login"], GITHUB_ACTOR_ID="32", GITHUB_REPOSITORY_OWNER_ID="32",
                   RELEASE_INPUT_MODE="stage-restore-observe", RESTORE_FINGERPRINTS=json.dumps(proof),
                   RESTORE_PREFLIGHT_SHA256=pin, RESTORE_OBSERVATION=json.dumps(observation), CANDIDATE_B64="", CANDIDATE_SHA256="")
        def collect(data, gh):
            binding = logs.dispatch_binding(data)
            return logs.verify(dict(data),binding,logs.common.sha256_value(binding),self.f.kit.staging_pins,self.f.kit.production,
                self.f.kit.template,opener=self.f.opener,fetch=self.contents.__getitem__,attest=self.attest,
                now=lambda:datetime(2026,11,27,15,0,tzinfo=timezone.utc),previous_run=True,github_get=gh)
        def gh(history_frame):
            return mock.Mock(side_effect=[json.dumps(run).encode(),json.dumps({"total_count":1,"jobs":[job]}).encode(),
                history_frame,json.dumps(run).encode()])
        for change in ({"GITHUB_RUN_ID":initial},{"GITHUB_ACTOR_ID":"99"},{"RELEASE_INPUT_MODE":"stage-restore-preflight"},
                       {"RESTORE_OBSERVATION":json.dumps(dict(observation,private="extra"))}):
            with self.subTest(change=list(change)), self.assertRaises(logs.common.ReleaseError):
                collect(dict(env,**change),gh(frame))
            self.assertFalse(self.f.calls)
        with self.assertRaises(logs.common.ReleaseError):
            collect(env,gh(frame+frame))
        self.assertFalse(self.f.calls)
        getter = gh(frame)
        observed = collect(env,getter)
        self.assertEqual(getter.call_count,4)
        self.assertEqual((observed["run_id"],observed["preflight_run_id"],observed["preflight_receipt_sha256"]),
                         (current,initial,logs.common.sha256_value(receipt)))
        self.assertEqual(observed["provider_writes"],0)
        self.assertTrue(observed["effective_database_users_verified"])
        self.assertEqual({row["component"] for row in observed["archived_component_observations"]}, set(logs.KINDS))

    def test_archive_reader_accepts_the_complete_spec_from_the_owner_proposal(self):
        self.use_component_commands()
        kit = self.f.kit
        folder = kit.state_path.parent
        audit = folder / "fork.har"
        plan, binding, logical = kit.restore_material(
            kit.target["team_sha256"], prior.RESTORED,
            fork_audit=(audit, logs.common.sha256_bytes(audit.read_bytes()), "2026-11-27T12:00:00Z"),
            proposed_stage_target=folder / "proposed-target.json",
        )
        receipt = self.binding["preflight"]
        submitted = overlay.apply_commands(logical, receipt["component_session_target"])
        proposal = overlay.review_proposal(binding, plan["protected_preflight"], receipt,
                                          logs.common.sha256_value(receipt), logical, submitted)
        self.app["spec"] = submitted
        self.dep["spec"] = submitted
        self.binding["restored_spec_sha256"] = proposal["submitted_spec_sha256"]

        observed = self.collect()
        self.assertTrue(observed["effective_database_users_verified"])
        self.assertEqual(observed["restored_spec_sha256"], proposal["submitted_spec_sha256"])
        self.assertEqual(observed["protected_preflight_sha256"], proposal["protected_preflight_sha256"])
        self.assertFalse(proposal["update_authorized"])
        self.assertEqual(observed["provider_writes"], 0)

    def test_raw_wrong_or_mixed_component_commands_cannot_claim_effective_users(self):
        self.use_component_commands()
        for group, name in (("services", logs.WEB), ("jobs", logs.JOB)):
            component, = [row for row in self.spec[group] if row["name"] == name]
            path, = [key for key in self.contents if name in key]
            raw = self.contents[path].replace(b"REREPLY_STAGING_RESTORE_SESSION_V1 ", b"")
            for change in (raw, self.contents[path] + raw,
                           self.contents[path].replace(b'"database":"rereply"', b'"database": "rereply"'),
                           self.contents[path].replace(b'"rereply_app"', b'"different_role"')):
                with self.subTest(name=name), mock.patch.dict(self.contents, {path:change}), self.assertRaises(logs.common.ReleaseError):
                    self.collect()
            for command in (component["run_command"] + " -rollback", "./rereply server -config config.toml",
                            component["run_command"].replace(self.f.pin, "b"*64)):
                with self.subTest(name=name), mock.patch.dict(component, run_command=command):
                    # Even an independently pinned digest of the changed spec must refuse.
                    with mock.patch.dict(self.binding, restored_spec_sha256=logs.contract.spec_fingerprint(self.spec)), self.assertRaises(logs.common.ReleaseError):
                        self.collect()
        with mock.patch.dict(self.binding, schema_version=1), self.assertRaises(logs.common.ReleaseError):
            self.collect()

    def test_framed_records_cannot_override_foreign_topology_source_or_deployment_drift(self):
        self.use_component_commands()
        relay = next(row for row in self.spec["services"] if row["name"] != logs.WEB)
        with mock.patch.dict(relay, run_command="./rereply version"):
            with mock.patch.dict(self.binding, restored_spec_sha256=logs.contract.spec_fingerprint(self.spec)), self.assertRaises(logs.common.ReleaseError):
                self.collect()
        self.attest.side_effect = lambda images, source: "f"*40
        with self.assertRaises(logs.common.ReleaseError):
            self.collect()
        self.assertFalse(any("/components/" in path for _, path in self.f.calls))
        self.attest.side_effect = lambda images, source: source
        def redeploy(path):
            if logs.JOB in path:
                self.app["active_deployment"]["id"] = prior.DEPLOY
            return self.contents[path]
        with self.assertRaises(logs.common.ReleaseError):
            self.collect(fetch=redeploy)

    def test_wrong_pin_or_preflight_run_or_original_deployment_refuses_before_provider(self):
        with self.assertRaises(logs.common.ReleaseError):
            self.collect(pin="2" * 64)
        for key, value in (("schema_version", True), ("restored_deployment_sha256", self.f.record["deployment_id_sha256"]),
                           ("preflight", dict(self.binding["preflight"], run_id="1"))):
            with self.subTest(key=key), mock.patch.dict(self.binding, {key: value}), self.assertRaises(logs.common.ReleaseError):
                self.collect()
        self.assertEqual(self.f.calls, [])

    def test_signature_failure_or_changed_active_deployment_refuses(self):
        self.attest.side_effect = None
        self.attest.return_value = "c" * 40
        with self.assertRaises(logs.common.ReleaseError):
            self.collect()
        self.assertFalse(any("/components/" in path for _, path in self.f.calls))
        self.attest.side_effect = lambda images, source: source
        def drift(path):
            if logs.JOB in path:
                self.app["active_deployment"]["id"] = prior.DEPLOY
            return self.contents[path]
        with self.assertRaises(logs.common.ReleaseError):
            self.collect(fetch=drift)

    def test_bad_manifest_swapped_objects_and_foreign_origin_refuse(self):
        for name, value in (("live", {"live_url":"wss://example.invalid"}),
                            ("ambiguous", {"historic_urls": [], "live_url": "wss://example.invalid"}),
                            ("aliased", self.manifest(logs.WEB)),
                            ("foreign", {"historic_urls": ["https://example.invalid/a/b/c/d?x=1"]})):
            with self.subTest(name=name), mock.patch.dict(self.manifest(logs.JOB), value, clear=True):
                with self.assertRaises(logs.common.ReleaseError):
                    self.collect()

    def test_archive_needs_exactly_one_complete_correctly_timed_report_per_component(self):
        key = next(iter(self.contents))
        original = self.contents[key]
        timestamp, raw = original.split(b" ", 1)
        expected = json.loads(raw)
        wrong = {"component": logs.JOB, "protected_preflight_sha256": "f"*64, "restored_private_endpoint_sha256": "e"*64,
                 "database": "postgres", "schema_version": True, "postgres_major": 16,
                 "verified_current_and_session_users": logs.SLOTS[logs.JOB]}
        cases = {"duplicate": original * 2, "missing": b"normal log\n", "truncated": original[:-3],
                 "missing final newline": original.rstrip(b"\n"),
                 "early": original.replace(timestamp, b"2026-11-27T14:00:00.000000000Z"),
                 "future": original.replace(timestamp, b"2026-11-27T15:00:00.000000001Z"),
                 "refused": original + timestamp + b" staging restore sessions refused\n",
                 "partial second": original + timestamp + b' {"schema_version":1,"component":"omnitech-web"'}
        for field, value in wrong.items():
            cases[field] = timestamp + b" " + json.dumps(dict(expected, **{field: value})).encode() + b"\n"
        for name, payload in cases.items():
            with self.subTest(name=name), mock.patch.dict(self.contents, {key:payload}):
                with self.assertRaises(logs.common.ReleaseError):
                    self.collect()

    def test_different_spec_and_job_digest_refuse_before_logs(self):
        with mock.patch.dict(self.binding, restored_spec_sha256="0"*64), self.assertRaises(logs.common.ReleaseError):
            self.collect()
        with mock.patch.dict(self.dep["jobs"][0], source_image_digest="sha256:"+"f"*64), self.assertRaises(logs.common.ReleaseError):
            self.collect()
        with mock.patch.dict(self.dep["services"][0], source_commit_hash="d"*40), self.assertRaises(logs.common.ReleaseError):
            self.collect()
        with mock.patch.dict(self.dep, created_at="1970-01-01T00:00:00Z"), self.assertRaises(logs.common.ReleaseError):
            self.collect()
        self.assertFalse(any("/components/" in path for _, path in self.f.calls))

    def test_predeploy_after_active_and_clock_before_activation_refuse(self):
        key = next(path for path in self.contents if logs.JOB in path)
        with mock.patch.dict(self.contents, {key: self.contents[key].replace(STAMP.encode(), b"2026-11-27T14:02:00.000000001Z")}):
            with self.assertRaises(logs.common.ReleaseError):
                self.collect()
        with mock.patch.dict(self.dep, phase_last_updated_at="2026-11-27T15:00:00.000000001Z"):
            with self.assertRaises(logs.common.ReleaseError):
                self.collect()

    def test_downloader_only_passes_content_header_and_checks_framing(self):
        connection = mock.Mock()
        response = connection.getresponse.return_value
        for label, body, status, length, encoding in (
                ("complete", gzip.compress(b"fixture"), 200, None, "gzip"),
                ("redirect", b"x", 302, None, "identity"),
                ("short", b"abc", 200, 4, "identity"),
                ("unfinished gzip", gzip.compress(b"fixture")[:-2], 200, None, "gzip")):
            with self.subTest(label=label), mock.patch.object(logs.http.client, "HTTPSConnection", return_value=connection) as tls:
                response.status, response.headers = status, Message()
                response.headers["Content-Length"] = str(length or len(body))
                response.headers["Content-Encoding"] = encoding
                response.read.return_value = body
                if label == "complete":
                    self.assertEqual(logs.download("/fixture"), b"fixture")
                else:
                    with self.assertRaises(logs.common.ReleaseError):
                        logs.download("/fixture")
                tls.assert_called_once_with(logs.ARCHIVE_HOST, timeout=20)
                connection.request.assert_called_with("GET", "/fixture", headers={"Accept-Encoding": "identity"})
                self.assertTrue(connection.close.called)


if __name__ == "__main__":
    unittest.main()
