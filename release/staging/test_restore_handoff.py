"""Exercise the actual owner journal and protected GET-only handoff using offline provider fixtures."""
import contextlib
import copy
import io
import json
from pathlib import Path
import unittest
from unittest import mock

import test_restore_component_overlay as prior
from test_setup import APP, RESTORED, SECRET
import restore_switch
import stage_restore_overlay as overlay


@contextlib.contextmanager
def interrupted_record_write():
    fdopen = restore_switch.submission.os.fdopen

    @contextlib.contextmanager
    def interrupted(fd, mode):
        with fdopen(fd, mode) as stream:
            write = stream.write

            def partial(payload):
                write(payload[:8])
                raise OSError("interrupted fixture write")

            with mock.patch.object(stream, "write", side_effect=partial):
                yield stream

    with mock.patch.object(restore_switch.submission.os, "fdopen", interrupted):
        yield


class HandoffTests(unittest.TestCase):
    def setUp(self):
        case = self.case = prior.ComponentOverlayTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.kit, self.f = case.kit, case.f
        prior.setup.save_private(self.kit.state_path, self.kit.state)
        self.receipt_path = case.folder / "protected-preflight.json"
        self.receipt_path.write_text(json.dumps(case.receipt))
        self.receipt_path.chmod(0o600)
        self.proposal_pin = overlay.common.sha256_value(case.review())
        self.switch = restore_switch.Switch(self.kit, case.team, RESTORED, case.plan["review_sha256"])
        self.switch.prepare(**case.options)
        signatures = mock.patch.object(restore_switch.stage_adapters, "verify_product_signatures")
        self.signatures = signatures.start()
        self.addCleanup(signatures.stop)

    def owner_submit(self, **opts):
        return self.switch.submit_owner_component(self.receipt_path, self.case.pin, self.proposal_pin,
                    **dict(self.case.options, maintenance_window=True, **opts))

    def history(self):
        return mock.patch.object(restore_switch.restore_preflight_receipt, "collect",
                    return_value={"receipt": self.case.receipt, "receipt_sha256": self.case.pin})

    def test_interrupted_reservation_never_publishes_a_partial_record(self):
        attempt = self.switch.attempt
        value = {"review_sha256": self.switch.review}
        with interrupted_record_write():
            with self.assertRaisesRegex(OSError, "interrupted fixture write"):
                restore_switch.reserve(attempt, value, "restore-attempt-consumed")
        self.assertFalse(attempt.exists())
        restore_switch.reserve(attempt, value, "restore-attempt-consumed")
        with self.assertRaisesRegex(prior.setup.Refused, "restore-attempt-consumed"):
            restore_switch.reserve(attempt, {}, "restore-attempt-consumed")
        self.assertEqual(self.switch.read(attempt), value)

    def test_interrupted_acknowledgement_still_allows_read_only_reconciliation(self):
        runner = self.f.runner
        original_do = runner.do
        original_reserve = restore_switch.reserve
        updates = []

        def provider(config, *args, **kwargs):
            if args[:2] == ("apps", "update"):
                updates.append(args)
                return [{"id": APP, "spec": json.loads(kwargs["input"]),
                         "pending_deployment": {"id": "88888888-8888-4888-8888-888888888888"}}]
            return original_do(config, *args, **kwargs)

        def reserve(path, value, code):
            if path == self.switch.ack:
                with interrupted_record_write():
                    original_reserve(path, value, code)
            else:
                original_reserve(path, value, code)

        with (mock.patch.object(runner, "do", side_effect=provider),
              mock.patch.object(runner, "release_idle", create=True), self.history(),
              mock.patch.object(restore_switch, "reserve", side_effect=reserve)):
            self.assertEqual(self.owner_submit()["status"], "outcome-unknown-reconcile")
            self.assertEqual(self.switch.reconcile()["status"], "source-still-active-outcome-unknown")
            with self.assertRaisesRegex(prior.setup.Refused, "attempt-consumed"):
                self.owner_submit()
        self.assertFalse(self.switch.ack.exists())
        self.assertTrue(self.switch.attempt.is_file())
        self.assertEqual(len(updates), 1)

    def test_operator_cli_submits_exact_spec_once_and_reconciles_provider_encryption(self):
        runner, kit = self.f.runner, self.kit
        original = runner.do
        new = "88888888-8888-4888-8888-888888888888"
        writes = []
        active = False
        def provider(config, *args, **kwargs):
            if args[:2] == ("apps", "update"):
                self.assertEqual((config,args), (kit.config, ("apps", "update", APP, "--spec", "-")))
                self.assertTrue((self.switch.attempt.parent / "reset.lock").is_file())
                self.assertTrue(self.switch.attempt.is_file())
                self.assertEqual(kit.state["pending_operation"], self.switch.marker)
                submitted = json.loads(kwargs["input"])
                self.assertEqual(submitted, self.case.submitted)
                for component in submitted["services"] + submitted["jobs"]:
                    for env in component["envs"]:
                        if (component["name"], env["key"]) in overlay.RESTORE_ROLES:
                            env["value"] = "EV[1:provider-fixture]"
                writes.append(submitted)
                return [{"id": APP, "spec": submitted, "pending_deployment": {"id": new}}]
            rows = original(config, *args, **kwargs)
            if active and args[:2] == ("apps", "get"):
                rows[0]["active_deployment"]["id"] = new
            if active and args[:2] == ("apps", "get-deployment"):
                rows[0]["id"] = new
            return rows
        folder = self.case.folder
        target, images = folder / "target.json", folder / "images.json"
        target.write_text(json.dumps(kit.target))
        images.write_text(json.dumps(kit.images))
        audit, audit_hash, start = self.case.options["fork_audit"]
        args = ["submit-owner-component", "--doctl-config", str(kit.config), "--target",str(target),"--images",str(images),
                "--private-file",str(kit.state_path),"--team-sha256",self.case.team,"--restored-postgres-id",RESTORED,
                "--review-sha256",self.switch.review,"--fork-har",str(audit),"--fork-har-sha256",audit_hash,
                "--drill-started-at",start,"--proposed-stage-target",str(self.case.options["proposed_stage_target"]),
                "--component-preflight-receipt",str(self.receipt_path),"--component-preflight-receipt-sha256",self.case.pin,
                "--component-proposal-sha256",self.proposal_pin,"--exclusive-maintenance-window"]
        out = io.StringIO()
        with (mock.patch.object(runner,"do",side_effect=provider), self.history() as history,
              mock.patch.object(runner,"release_idle",create=True) as idle,
              mock.patch.object(Path,"home",return_value=folder.parent), mock.patch.object(prior.setup,"Setup",return_value=kit),
              contextlib.redirect_stdout(out)):
            self.assertEqual(restore_switch.main(args), 0)
            self.assertEqual(len(writes),1)
            self.assertEqual(idle.call_count,2)
            history.assert_called_once_with(runner,self.case.receipt["run_id"],self.f.record,self.f.pin)
            self.assertEqual(self.signatures.call_args.args[1:3], (self.case.plan["images"],self.f.record["source_sha"]))
            self.assertEqual(json.loads(out.getvalue())["status"],"response-recorded")
            self.assertEqual(self.switch.reconcile()["status"],"component-response-recorded-source-still-active")
            with self.assertRaisesRegex(prior.setup.Refused,"restore-attempt-consumed"):
                self.owner_submit()
            active = True
            runner.spec = writes[0]
            observed = self.switch.reconcile()
            self.assertEqual(observed["status"],"acknowledged-target-active-urls-unverified")
            dispatched = observed["archive_dispatch_inputs"]
            self.assertEqual(dispatched["mode"],"stage-restore-observe")
            self.assertEqual(json.loads(dispatched["restore_observation"]),
                {"preflight_run_id":self.case.receipt["run_id"], "restored_deployment_sha256":overlay.common.sha256_text(new),
                 "restored_spec_sha256":overlay.contract.spec_fingerprint(writes[0])})
        for secret in (SECRET,APP,RESTORED,new,"postgresql://","EV["):
            self.assertNotIn(secret, out.getvalue()+self.switch.attempt.read_text()+self.switch.ack.read_text()+json.dumps(dispatched))

    def test_operator_shared_lock_and_late_release_activity_refuse_update(self):
        lock = self.switch.attempt.parent / "reset.lock"
        with prior.setup.maintenance_lock(lock), self.assertRaises(FileExistsError):
            self.owner_submit()
        with self.history(), mock.patch.object(self.f.runner,"release_idle",create=True,
                side_effect=[None, prior.setup.Refused("release-active")]), self.assertRaisesRegex(prior.setup.Refused,"release-active"):
            self.owner_submit()
        self.assertTrue(self.switch.attempt.is_file())
        self.assertFalse(self.switch.ack.exists())
        self.assertFalse(self.f.runner.writes)

    def test_provider_response_requires_one_new_id_and_the_complete_reviewed_spec(self):
        new = "88888888-8888-4888-8888-888888888888"
        app = {"id":APP,"spec":self.case.submitted,"pending_deployment":{"id":new}}
        target = self.switch.read(self.case.options["proposed_stage_target"])
        original = {"source_deployment_sha256":self.f.record["deployment_id_sha256"]}
        def check(value):
            return restore_switch.submission.response_identity({"app":value},target,original,self.case.submitted)
        self.assertEqual(check(app)["deployment_sha256"],overlay.common.sha256_text(new))
        for change in ("foreign app", "no new deployment", "two deployments", "command", "extra secret"):
            value = copy.deepcopy(app)
            if change == "foreign app": value["id"] = new
            if change == "no new deployment": value.pop("pending_deployment")
            if change == "two deployments": value["in_progress_deployment"] = {"id":"99999999-9999-4999-8999-999999999999"}
            if change == "command": value["spec"]["jobs"][0]["run_command"] = "./rereply rls-migrate -config config.toml"
            if change == "extra secret":
                env = next(env for component in value["spec"]["services"] for env in component["envs"]
                           if env.get("type") == "SECRET" and (component["name"],env["key"]) not in overlay.RESTORE_ROLES)
                env["value"] = "EV[1:changed-unrelated]"
            with self.subTest(change=change), self.assertRaises(overlay.common.ReleaseError):
                check(value)

    def test_operator_lost_response_and_reauthentication_failure(self):
        with mock.patch.object(self.f.runner,"release_idle",create=True), self.history() as history:
            expected = history.return_value
            history.return_value = dict(expected,receipt_sha256="a"*64)
            with self.assertRaisesRegex(prior.setup.Refused, "preflight-receipt"):
                self.owner_submit()
            self.assertFalse(self.switch.attempt.exists())
            history.return_value = expected
            self.signatures.side_effect = overlay.common.ReleaseError("attestation-unverified:stage-image")
            with self.assertRaises(overlay.common.ReleaseError):
                self.owner_submit()
            self.assertFalse(self.switch.attempt.exists())
            self.signatures.side_effect = None
            original = self.f.runner.do
            def lost(config,*args,**kwargs):
                if args[:2] == ("apps","update"):
                    raise TimeoutError()
                return original(config,*args,**kwargs)
            with mock.patch.object(self.f.runner,"do",side_effect=lost):
                self.assertEqual(self.owner_submit()["status"],"outcome-unknown-reconcile")
            self.assertFalse(self.switch.ack.exists())
            self.assertEqual(self.switch.reconcile()["status"],"source-still-active-outcome-unknown")
            with self.assertRaisesRegex(prior.setup.Refused, "attempt-consumed"):
                self.owner_submit()
