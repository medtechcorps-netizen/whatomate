"""Owner plan and protected preflight fixtures exercise the public command proposal end to end."""
import contextlib
import copy
import io
import json
from pathlib import Path
import unittest
from unittest import mock

import test_restore_preflight as prior
import setup
import stage_restore_overlay as overlay


class ComponentOverlayTests(unittest.TestCase):
    def setUp(self):
        f = self.f = prior.PreflightTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.kit = f.kit
        self.receipt = f.run_preflight()
        self.pin = overlay.common.sha256_value(self.receipt)
        self.folder = self.kit.state_path.parent
        audit = self.folder / "fork.har"
        self.options = {"fork_audit": (audit, overlay.common.sha256_bytes(audit.read_bytes()), "2026-11-27T12:00:00Z"),
                        "proposed_stage_target": self.folder / "proposed-target.json"}
        self.team = self.kit.target["team_sha256"]
        self.plan, self.binding, self.logical = self.kit.restore_material(self.team, prior.RESTORED, **self.options)
        self.session = self.receipt["component_session_target"]
        self.submitted = overlay.apply_commands(self.logical, self.session)

    def review(self, **kwargs):
        args = dict(binding=self.binding, fingerprints=self.plan["protected_preflight"], preflight_receipt=self.receipt,
                    receipt_sha256=self.pin, logical_spec=self.logical, submitted_spec=self.submitted)
        return overlay.review_proposal(**dict(args, **kwargs))

    def test_owner_cli_proposes_two_commands_after_completed_protected_preflight(self):
        base = self.f.file.parent
        receipt = self.folder / "component-preflight.json"
        receipt.write_text(json.dumps(self.receipt, indent=2) + "\n")
        receipt.chmod(0o600)
        target, images = base / "target.json", base / "images.json"
        target.write_text(json.dumps(self.kit.target))
        images.write_text(json.dumps(self.kit.images))
        audit, audit_pin, start = self.options["fork_audit"]
        args = ["restore-switch", "--plan", "--doctl-config", str(self.kit.config), "--target", str(target),
                "--images", str(images), "--private-file", str(self.kit.state_path), "--team-sha256", self.team,
                "--restored-postgres-id", prior.RESTORED, "--fork-har", str(audit), "--fork-har-sha256", audit_pin,
                "--drill-started-at", start, "--proposed-stage-target", str(self.options["proposed_stage_target"]),
                "--component-preflight-receipt", str(receipt), "--component-preflight-receipt-sha256", self.pin]
        # Exercise a newly constructed Setup through main. Only the provider/Git runner and image attestation are doubles.
        checkout = base / "checkout"
        for file, content in (("release/deployment/ship-target.json", self.kit.production),
                              ("release/deployment/ship-target-staging.json", self.kit.staging_pins),
                              ("release/staging/app-spec.template.yaml", self.kit.template)):
            destination = checkout / file
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(content))
        setup.save_private(self.kit.state_path, self.kit.state)
        stdout = io.StringIO()
        before = self.kit.state_path.read_bytes()
        with (mock.patch.object(Path, "home", return_value=base), mock.patch.object(self.f.runner, "root", checkout),
              mock.patch.object(setup, "Runner", return_value=self.f.runner), mock.patch.object(setup.Setup, "verify_images"),
              contextlib.redirect_stdout(stdout)):
            self.assertEqual(setup.main(args), 0)
        plan = json.loads(stdout.getvalue())
        proposal = plan.pop("component_command_proposal")
        self.assertEqual(plan.pop("component_command_proposal_sha256"), overlay.common.sha256_value(proposal))
        self.assertEqual(plan, self.plan)
        self.assertEqual(proposal, self.review())
        for name, command in proposal["commands"].items():
            tag = "staging-restore-web" if name == overlay.WEB else "staging-restore-pre-deploy"
            self.assertEqual(command.split(), ["./rereply", tag, "-restored-endpoint-sha256", self.session["restored_private_endpoint_sha256"],
                                               "-protected-preflight-sha256", self.plan["protected_preflight_sha256"]])
        for value in (prior.SECRET, "postgresql://", prior.RESTORED, prior.APP, '"services":', '"envs":', str(receipt)):
            self.assertNotIn(value, stdout.getvalue())
        self.assertEqual(self.kit.state_path.read_bytes(), before)
        self.assertEqual(self.f.runner.writes, [])
        self.assertFalse(proposal["update_authorized"])

    def test_raw_payload_and_normalized_private_projection_have_distinct_meanings(self):
        result = self.review()
        self.assertEqual(result["logical_spec_sha256"], self.binding["target_spec"])
        self.assertEqual(result["submitted_spec_sha256"], overlay.contract.spec_fingerprint(self.submitted))
        self.assertEqual(result["submitted_payload_sha256"], overlay.common.sha256_value(self.submitted))
        changes = overlay.contract.spec_images.changed_leaf_pointers(self.logical, self.submitted)
        self.assertEqual(sorted(changes), ["/jobs/0/run_command", "/services/0/run_command"])
        changed = copy.deepcopy(self.submitted)
        changed["services"].reverse()
        self.assertEqual(overlay.contract.spec_fingerprint(changed), result["submitted_spec_sha256"])
        with self.assertRaises(overlay.common.ReleaseError):
            self.review(submitted_spec=changed)
        self.assertNotIn("run_command", self.logical["services"][0])

    def test_private_baseline_secret_and_unrelated_submitted_changes_refuse(self):
        for label, modify in (
                ("secret", lambda s: next(e for e in s["services"][0]["envs"] if e["type"] == "SECRET").update(value="differing-secret")),
                ("count", lambda s: s["services"][0].update(instance_count=True)),
                ("default", lambda s: s.update(workers=[])),
                ("extra setting", lambda s: s["jobs"][0].update(instance_count=2)),
                ("extra command", lambda s: s["services"][1].update(run_command="./rereply server")),
                ("job command", lambda s: s["jobs"][0].update(run_command="./rereply rls-migrate -config config.toml")),
                ("omitted slot", lambda s: s["services"][0].pop("run_command"))):
            changed = copy.deepcopy(self.submitted)
            modify(changed)
            with self.subTest(label=label), self.assertRaises(overlay.common.ReleaseError):
                self.review(submitted_spec=changed)
        logical = copy.deepcopy(self.logical)
        next(e for e in logical["jobs"][0]["envs"] if e["type"] == "SECRET")["value"] = "replacement"
        with self.assertRaises(overlay.common.ReleaseError):
            self.review(logical_spec=logical, submitted_spec=overlay.apply_commands(logical, self.session))

    def test_command_builder_refuses_nonbaseline_commands_and_duplicate_components(self):
        for label in ("web command", "job command", "job kind", "duplicate"):
            logical = copy.deepcopy(self.logical)
            if label == "web command": logical["services"][0]["run_command"] = "custom"
            if label == "job command": logical["jobs"][0]["run_command"] += " --other"
            if label == "job kind": logical["jobs"][0]["kind"] = "POST_DEPLOY"
            if label == "duplicate": logical["jobs"] += [logical["jobs"][0]]
            with self.subTest(label=label), self.assertRaises(overlay.common.ReleaseError):
                overlay.apply_commands(logical, self.session)

    def test_reviewed_proposal_binds_raw_logical_and_submitted_specs_even_when_provider_normalizes(self):
        expected = overlay.common.sha256_value(self.review())
        self.review(expected_proposal_sha256=expected)
        logical = dict(self.logical, workers=[])
        self.assertEqual(overlay.contract.spec_fingerprint(logical), self.binding["target_spec"])
        submitted = overlay.apply_commands(logical, self.session)
        self.assertEqual(overlay.contract.spec_fingerprint(submitted), self.review()["submitted_spec_sha256"])
        with self.assertRaises(overlay.common.ReleaseError):
            self.review(logical_spec=logical, submitted_spec=submitted, expected_proposal_sha256=expected)

    def test_stale_receipt_source_pin_role_and_type_refuse(self):
        with self.assertRaises(overlay.common.ReleaseError):
            self.review(receipt_sha256="0"*64)
        for field, value in (("run_attempt", True), ("source_sha", "d"*40), ("source_deployment_verified", False),
                             ("effective_database_users_verified", True), ("configured_database_roles", {})):
            altered = dict(self.receipt, **{field: value})
            with self.subTest(field=field), self.assertRaises(overlay.common.ReleaseError):
                self.review(preflight_receipt=altered, receipt_sha256=overlay.common.sha256_value(altered))
        fp = dict(self.plan["protected_preflight"], restored_private_endpoint_sha256="0"*64)
        with self.assertRaises(overlay.common.ReleaseError):
            self.review(fingerprints=fp)

    def test_wrong_command_flags_and_pins_refuse(self):
        for field in ("protected_preflight_sha256", "restored_private_endpoint_sha256"):
            changed = overlay.apply_commands(self.logical, dict(self.session, **{field: "0"*64}))
            with self.subTest(field=field), self.assertRaises(overlay.common.ReleaseError):
                self.review(submitted_spec=changed)
        command = self.submitted["jobs"][0]["run_command"]
        with mock.patch.dict(self.submitted["jobs"][0], run_command=command+" -extra"), self.assertRaises(overlay.common.ReleaseError):
            self.review()

    def test_receipt_inputs_require_read_only_plan_and_complete_prior_handoff(self):
        stderr = io.StringIO()
        with (contextlib.redirect_stderr(stderr), mock.patch.object(Path, "home", return_value=self.f.file.parent),
              mock.patch.object(setup, "Setup", side_effect=AssertionError("unreachable"))):
            for args in (["restore-switch", "--plan", "--component-preflight-receipt", "x"],
                         ["db", "--component-preflight-receipt", "x", "--component-preflight-receipt-sha256", self.pin]):
                self.assertEqual(setup.main(args), 1)
        self.assertEqual(stderr.getvalue().count("restore-component-preflight-arguments"), 2)
        with self.assertRaisesRegex(setup.Refused, "restore-component-preflight-arguments"):
            self.kit.restore_plan(self.team, prior.RESTORED, component_preflight=("missing", self.pin))


if __name__ == "__main__":
    unittest.main()
