"""Owner staging restore journal and one-shot provisioner command for a reviewed component switch."""
import argparse
import json
from pathlib import Path
import sys

import setup
import record_transport
import restore_preflight_receipt
import stage_adapters
import stage_restore
import restore_response as submission

require = setup.require
common = setup.ship_common
contract = setup.stage_contract


def reserve(path, value, consumed_code):
    """Reserve once. An interrupted or partial record is consumed until owner reconciliation."""
    try:
        submission.reserve(path, value)
    except FileExistsError:
        raise setup.Refused(consumed_code) from None


def require_owner_login(runner):
    actor = setup.object_json(runner.run(["gh", "api", "--hostname", "github.com", "user"]))
    repo = setup.object_json(runner.run(["gh", "api", "--hostname", "github.com", "repos/" + setup.REPOSITORY]))
    owner = repo.get("owner") or {}
    require(repo.get("id") == record_transport.REPOSITORY_ID
            and repo.get("full_name") == setup.REPOSITORY and actor.get("type") == owner.get("type") == "User"
            and actor.get("login") == owner.get("login") == common.APPROVER_LOGIN
            and type(actor.get("id")) is int and actor["id"] > 0
            and type(owner.get("id")) is int and actor["id"] == owner["id"],
            "restore-owner-identity")


class Switch:
    def __init__(self, kit, team, restored, review):
        require(isinstance(review, str) and setup.SHA.fullmatch(review), "restore-review-sha256")
        require(team == kit.staging_pins.get("team_uuid_sha256") and setup.canonical_uuid(restored), "restore-journal-target")
        self.kit, self.team, self.restored, self.review = kit, team, restored, review
        self.marker = "restore-switch:" + review
        parent = setup.private_path(kit.state_path, kit.runner.root).parent
        setup.check_private_state(kit.state_path, kit.runner)
        self.journal = parent / ("restore-switch-" + review + ".json")
        # The same application/state directory cannot start a second attempt under a different review.
        self.attempt = parent / "restore-switch-attempt.json"
        self.ack = parent / ("restore-switch-" + review + "-response.json")

    def read(self, path):
        return setup.object_json(setup.read_restore_input(path, 2 * 1024 * 1024, self.kit.runner))

    def report(self, status):
        return {"profile": "staging", "review_sha256": self.review, "status": status,
                "protected_stage_eligible": False, "drill_complete": False}

    def compare_contact(self, handoff, baseline_path, baseline_sha256, restored_path):
        """Compare two owner-captured GETs for one contact in the existing synthetic fixture."""
        code = "restore-contact-observation"
        journal = self.read(self.journal)
        require(common.sha256_value(journal) == self.review == handoff["fingerprints"]["review_sha256"], code)
        plan = journal["plan"]
        canary = self.kit.state["canary"]
        klinik = canary["fixture"]["descriptor"]["klinik"]
        contact_ids = {row["contact_id"] for row in klinik["conversations"].values()}
        instant = setup.stage_restore_contract.provider_instant

        def read(path, expected_deployment, pin=None):
            raw = setup.read_restore_input(Path(path), 16384, self.kit.runner)
            digest = common.sha256_bytes(raw)
            require(pin is None or digest == pin, "restore-contact-baseline-pin")
            sample = setup.object_json(raw)
            common.exact_keys(sample, {"method", "url", "status", "organization_id", "deployment_id",
                                       "observed_at", "data"}, code)
            data = sample["data"]
            common.exact_keys(data, {"id", "profile_name", "whatsapp_account", "created_at", "updated_at"}, code)
            require(sample["method"] == "GET" and type(sample["status"]) is int and sample["status"] == 200
                    and sample["organization_id"] == klinik["organization_id"] and data["id"] in contact_ids
                    and sample["url"] == canary["origin"] + "/api/contacts/" + data["id"]
                    and setup.canonical_uuid(sample["deployment_id"]) and setup.digest(sample["deployment_id"]) == expected_deployment
                    and isinstance(data["profile_name"], str) and data["whatsapp_account"] == klinik["meta"]["legacy_account_name"], code)
            observed = instant(sample["observed_at"])
            fields = dict(data, created_at=instant(data["created_at"]), updated_at=instant(data["updated_at"]))
            require(fields["created_at"] <= fields["updated_at"] <= observed, code)
            return fields, observed, digest

        try:
            original, before, original_digest = read(baseline_path, plan["deployment_id_sha256"], baseline_sha256)
            restored, after, restored_digest = read(restored_path, handoff["restored_deployment_sha256"])
            pitr = plan["pitr"]
            require(before <= instant(pitr["recovery_point"]) < instant(pitr["restored_created_at"]) <= after
                    and after[0] <= common.utc_now()
                    and plan["deployment_id_sha256"] != handoff["restored_deployment_sha256"], code)
        except (ValueError, TypeError, OverflowError):
            raise setup.Refused(code) from None
        require(original == restored, "restore-contact-data-differs")
        receipt = {"review_sha256": self.review, "recovery_point": pitr["recovery_point"],
                   "source_deployment_sha256": plan["deployment_id_sha256"],
                   "restored_deployment_sha256": handoff["restored_deployment_sha256"],
                   "source_sample_sha256": original_digest, "restored_sample_sha256": restored_digest}
        payload = common.canonical_file_bytes(receipt)
        fingerprint = common.sha256_bytes(payload)
        path = self.journal.with_name(self.journal.stem + "-contact-" + fingerprint + ".json")
        try:
            setup.stage_fixture.publish_private(path, receipt)
        except FileExistsError:
            pass
        require(setup.read_restore_input(path, 2048, self.kit.runner) == payload, "restore-contact-receipt")
        submission.sync_directory(path.parent)
        return dict(receipt, receipt_file_sha256=fingerprint)

    def close_original(self, *, maintenance_window=False, observed_stage_target=None):
        """Retire a consumed attempt only after the existing ordinary source target is back in service."""
        require(maintenance_window is True, "restore-exclusive-maintenance-window")
        with setup.maintenance_lock(self.attempt.parent / "reset.lock"):
            return self._close_original(observed_stage_target)

    def _close_original(self, observed_stage_target):
        kit, runner = self.kit, self.kit.runner
        close_path = self.journal.with_name(self.journal.stem + "-closed.json")
        previous = self.read(close_path) if close_path.exists() else None
        binding, ack = self.read(self.journal), self.read(self.ack)
        common.exact_keys(ack, {"review_sha256", "deployment_sha256", "accepted_spec"}, "restore-response")
        common.require_sha256(ack["deployment_sha256"], "restore-response")
        common.require_sha256(ack["accepted_spec"], "restore-response")
        require(common.sha256_value(binding) == self.review == ack["review_sha256"]
                and binding["plan"]["team_sha256"] == self.team
                and binding["plan"]["restored_postgres_id_sha256"] == setup.digest(self.restored), "restore-close-review")
        require_owner_login(runner)
        runner.release_idle()
        state = self.read(kit.state_path)
        require(state == kit.state and state.get("target") == kit.target, "restore-close-state")
        pending = state.get("pending_operation")
        if pending is None:
            require(previous is not None and previous.get("review_sha256") == self.review
                    and previous.get("ack_sha256") == common.sha256_value(ack)
                    and previous.get("final_state_sha256") == common.sha256_value(state), "restore-close-state")
            if not self.attempt.exists():
                return self.closed_report(previous, binding)
        else:
            require(pending == self.marker, "restore-close-state")
        attempt = self.read(self.attempt)
        if previous is not None:
            require(previous.get("attempt") == attempt, "restore-attempt-different")
        original = dict(state)
        original.pop("pending_operation", None)
        if pending is not None:
            require(common.sha256_value(original) == binding["owner_state"], "restore-close-state")
        final_state, sealed = self.final_source_receipt(binding, ack, attempt, original, observed_stage_target)
        require(self.read(kit.state_path) == state and self.read(self.journal) == binding
                and self.read(self.attempt) == attempt and self.read(self.ack) == ack, "restore-close-state")
        if previous is None:
            setup.stage_fixture.publish_private(close_path, sealed)
            submission.sync_directory(close_path.parent)
        else:
            require(previous == sealed, "restore-close-state")
        if pending is not None:
            setup.save_private(kit.state_path, final_state)
            submission.sync_directory(kit.state_path.parent)
            kit.state = final_state
        require(self.read(close_path) == sealed and self.read(kit.state_path) == final_state
                and self.read(self.attempt) == sealed["attempt"], "restore-close-state")
        self.attempt.unlink()
        submission.sync_directory(self.attempt.parent)
        return self.closed_report(sealed, binding)

    def closed_report(self, sealed, binding):
        return {**self.report("closed-on-original-target"), "ordinary_target_sha256": sealed["ordinary_target_sha256"],
                "verified_final_postgres_id_sha256": binding["plan"]["source_postgres_id_sha256"],
                "deployment_sha256": sealed["deployment_sha256"], "spec_sha256": sealed["spec_sha256"]}

    def final_source_receipt(self, binding, ack, attempt, original, observed_stage_target):
        kit, runner = self.kit, self.kit.runner
        submitted_spec, _ = self.observed_component_target(binding, attempt)
        handoff = attempt["component_handoff"]
        proof = handoff["fingerprints"]
        require(handoff["preflight"].get("authority") == "staging-owner"
                and setup.digest(self.restored) == proof["restored_postgres_id_sha256"], "restore-close-review")
        target = setup.stage_fixture.export_target(original, kit.staging_pins, kit.production, kit.template)
        stage_restore.check_original_target(target, proof, kit.staging_pins)
        # The provider can re-encrypt the three restored role values during submission.
        # In that case the independent target export records the live accepted spec and deployment.
        if observed_stage_target is None:
            require(ack["accepted_spec"] == submitted_spec, "restore-close-stage-observation")
        else:
            observed_path = setup.private_path(observed_stage_target, runner.root)
            require(observed_path.parent == self.journal.parent, "restore-target-private-directory")
            expected = {"schema_version": 1, "profile": "staging-restore", "source_target": target,
                        "restore": self.ordinary_handoff(handoff, ack["deployment_sha256"], ack["accepted_spec"])}
            require(common.canonical_payload_bytes(self.read(observed_path)) == common.canonical_payload_bytes(expected),
                    "restore-close-stage-observation")

        def observe():
            head = kit.preflight(reconciling=self.marker)
            if head != proof["source_sha"]:
                runner.git("merge-base", "--is-ancestor", proof["source_sha"], head)
            account = setup.one(runner.do(kit.config, "account", "get"))
            firewalls = {target[k]: kit.firewall(target[k]) for k in ("postgres_id", "valkey_id")}
            contract.validate_inventory(account, kit.apps, kit.cluster_inventory, firewalls,
                                        target, kit.staging_pins, kit.production)
            endpoint = kit.postgres_endpoint(target["postgres_id"], private=True)
            require(setup.digest(endpoint) == proof["source_private_endpoint_sha256"], "restore-close-endpoint")
            spec, images, live = kit.restore_observation(target["app_id"], ordinary_target=target)
            old_images = binding["plan"]["images"]
            comparable = spec if images == old_images else contract.set_images(spec, old_images)
            require(contract.spec_fingerprint(comparable) == binding["source_spec"]
                    and setup.digest(live[0]) != ack["deployment_sha256"], "restore-close-original-spec")
            return live, images

        live, images = observe()
        stage_adapters.verify_product_signatures(setup.LocalGh(runner), images, proof["source_sha"],
                                                 setup.release_record.load_bootstrap())
        runner.health(target["origin"])
        runner.release_idle()
        require((live, images) == observe(), "restore-close-observation-changed")
        final_state = dict(original, deployment_id=live[0])
        sealed = {"schema_version": 1, "review_sha256": self.review, "ack_sha256": common.sha256_value(ack),
                  "attempt": attempt, "final_state_sha256": common.sha256_value(final_state),
                  "ordinary_target_sha256": common.sha256_value(target), "deployment_sha256": setup.digest(live[0]),
                  "spec_sha256": live[1]}
        if observed_stage_target is not None:
            sealed["observed_stage_target_sha256"] = common.sha256_value(expected)
        return final_state, sealed

    def prepare(self, **options):
        require(not self.attempt.exists(), "restore-attempt-consumed")
        plan, binding, _ = self.kit.restore_material(self.team, self.restored, **options)
        require(binding and plan.get("review_sha256") == self.review, "restore-review-changed")
        reserve(self.journal, binding, "restore-journal-consumed")
        return self.report("prepared")

    def _component_material(self, receipt_path, receipt_pin, proposal_pin, **options):
        """Rebuild the private proposed payload against the unconsumed owner journal."""
        def prepared():
            require(not self.attempt.exists() and not self.ack.exists()
                    and not self.kit.state.get("pending_operation"), "restore-attempt-consumed")
            record = self.read(self.journal)
            require(common.sha256_value(record) == self.review and
                    common.sha256_value(self.read(self.kit.state_path)) == record["owner_state"], "restore-journal-drift")
            return record

        saved = prepared()
        plan, binding, logical = self.kit.restore_material(self.team, self.restored, **options)
        require(common.canonical_payload_bytes(binding) == common.canonical_payload_bytes(saved)
                and plan["review_sha256"] == self.review, "restore-review-changed")
        owner = receipt_path is None
        if owner:
            receipt = setup.stage_restore_overlay.owner_preflight(plan["protected_preflight"])
            if receipt_pin is None:
                receipt_pin = common.sha256_value(receipt)
        else:
            receipt = common.loads_strict(setup.read_restore_input(receipt_path, 16384, self.kit.runner),
                                          code="input-invalid:restore-component-receipt")
        require(isinstance(receipt, dict) and isinstance(receipt.get("component_session_target"), dict),
                "restore-component-preflight-receipt")
        submitted = setup.stage_restore_overlay.apply_commands(logical, receipt["component_session_target"])
        proposal = setup.stage_restore_overlay.review_proposal(binding, plan["protected_preflight"], receipt,
                       receipt_pin, logical, submitted, expected_proposal_sha256=proposal_pin, owner=owner)
        require(common.canonical_payload_bytes(prepared()) == common.canonical_payload_bytes(saved), "restore-journal-drift")
        handoff = {"schema_version": 1, "fingerprints": plan["protected_preflight"], "preflight": receipt,
                   "proposal": proposal, "source_images": plan["images"]}
        return handoff, logical

    def observed_component_target(self, binding, attempt):
        require(set(attempt) == {"review_sha256", "component_handoff", "owner_preflight_receipt_sha256"} and
                attempt["review_sha256"] == self.review, "restore-attempt-different")
        try:
            handoff = attempt["component_handoff"]
            proof, receipt, proposal = handoff["fingerprints"], handoff["preflight"], handoff["proposal"]
            pin = common.sha256_value(proof)
            stage_restore.reviewed_fingerprints(proof, pin)
            if receipt.get("authority") == "staging-owner":
                expected_receipt = setup.stage_restore_overlay.owner_preflight(proof)
            else:
                expected_receipt = stage_restore.receipt({"sha": proof["source_sha"], "run_id": receipt["run_id"], "run_attempt": 1},
                                                         proof, pin, setup.stage_restore_overlay.ROLES)
            require(common.sha256_value(receipt) == common.sha256_value(expected_receipt) ==
                    attempt["owner_preflight_receipt_sha256"] == proposal["preflight_receipt_sha256"] and
                    proof["review_sha256"] == self.review == proposal["review_sha256"] and
                    proof["source_sha"] == binding["plan"]["source_sha"] and
                    proof["source_spec_sha256"] == binding["source_spec"] and
                    proof["deployment_id_sha256"] == binding["plan"]["deployment_id_sha256"] and
                    proof["restored_postgres_id_sha256"] == binding["plan"]["restored_postgres_id_sha256"] and
                    proposal["logical_spec_sha256"] == binding["target_spec"], "restore-component-attempt")
            return (common.require_sha256(proposal["submitted_spec_sha256"], "restore-component-attempt"),
                    common.require_sha256(proposal["submitted_public_spec_sha256"], "restore-component-attempt"))
        except (TypeError, KeyError):
            raise setup.Refused("restore-component-attempt") from None

    def submit_owner_component(self, receipt_path, receipt_pin, proposal_pin, *, maintenance_window=False, **options):
        """Submit from the provisioner's canonical state during the owner's exclusive staging window."""
        require(maintenance_window is True, "restore-exclusive-maintenance-window")
        with setup.maintenance_lock(self.attempt.parent / "reset.lock"):
            return self._submit_owner_component(receipt_path, receipt_pin, proposal_pin, options)

    def _submit_owner_component(self, receipt_path, receipt_pin, proposal_pin, options):
        runner = self.kit.runner
        require(not self.attempt.exists(), "restore-attempt-consumed")
        runner.release_idle()
        handoff, _ = self._component_material(receipt_path, receipt_pin, proposal_pin, **options)
        proof = handoff["fingerprints"]
        if receipt_path is None:
            receipt_pin = common.sha256_value(handoff["preflight"])
            require_owner_login(runner)
        else:
            historical = restore_preflight_receipt.collect(runner, handoff["preflight"]["run_id"],
                                                          proof, common.sha256_value(proof))
            require(historical["receipt_sha256"] == receipt_pin and historical["receipt"] == handoff["preflight"],
                    "restore-component-preflight-receipt")
        bootstrap = setup.release_record.load_bootstrap()
        images = handoff["source_images"]
        require(not set(images.values()).intersection(bootstrap["images"].values()), "restore-source-needs-component-commands")
        stage_adapters.verify_product_signatures(setup.LocalGh(runner), images, proof["source_sha"], bootstrap)
        fresh, logical = self._component_material(receipt_path, receipt_pin, proposal_pin, **options)
        require(common.canonical_payload_bytes(fresh) == common.canonical_payload_bytes(handoff), "restore-review-changed")
        submitted = setup.stage_restore_overlay.apply_commands(logical, handoff["preflight"]["component_session_target"])
        require(common.sha256_value(submitted) == handoff["proposal"]["submitted_payload_sha256"], "restore-review-changed")
        binding = self.read(self.journal)
        target = self.read(options["proposed_stage_target"])
        require(common.sha256_value(target) == proof["proposed_target_sha256"] and
                target["app_id"] == self.kit.state["app_id"], "restore-review-changed")
        attempt = {"review_sha256": self.review, "component_handoff": handoff, "owner_preflight_receipt_sha256": receipt_pin}
        self.observed_component_target(binding, attempt)
        reserve(self.attempt, attempt, "restore-attempt-consumed")
        require(self.read(self.kit.state_path) == self.kit.state and common.sha256_value(self.read(self.journal)) == self.review
                and not self.ack.exists(), "restore-journal-drift")
        self.kit.checkpoint(self.marker)
        runner.release_idle()
        app_id = self.kit.state["app_id"]
        _, _, observed = self.kit.restore_observation(app_id)
        require(setup.digest(observed[0]) == proof["deployment_id_sha256"] and observed[1] == binding["source_spec"]
                and setup.digest(observed[2]) == binding["source_updated"], "restore-review-changed")
        try:
            app = setup.one(runner.do(self.kit.config, "apps", "update", app_id, "--spec", "-",
                                      input=common.canonical_payload_bytes(submitted)))
            response = submission.response_identity({"app": app}, target, {"source_deployment_sha256": proof["deployment_id_sha256"]},
                                                    submitted)
            ack = {"review_sha256": self.review, "deployment_sha256": response["deployment_sha256"],
                   "accepted_spec": response["accepted_spec_sha256"]}
            reserve(self.ack, ack, "restore-response-exists")
        except Exception:
            return self.report("outcome-unknown-reconcile")
        return {**self.report("response-recorded"), **response}

    def observe(self, binding, attempted, ack, component_public_spec=None):
        kit, plan = self.kit, binding["plan"]
        head = kit.preflight(reconciling=self.marker)
        pins = contract.validate_pins(kit.staging_pins, kit.production)
        if head != plan["source_sha"]:
            kit.runner.git("merge-base", "--is-ancestor", plan["source_sha"], head)
        require(self.team == plan["team_sha256"] == kit.target["team_sha256"] and
                setup.digest(self.restored) == plan["restored_postgres_id_sha256"], "restore-journal-target")
        app_id = kit.state["app_id"]
        state = dict(kit.state)
        state.pop("pending_operation", None)
        require(common.sha256_value(state) == binding["owner_state"] and setup.digest(app_id) ==
                plan["app_id_sha256"] == pins["app_id_sha256"], "restore-journal-target")
        restored = kit.restore_inventory(self.restored, app_id)
        require(setup.digest(restored["name"]) == plan["restored_name_sha256"] and
                restored.get("created_at") == plan["pitr"]["restored_created_at"], "restore-journal-target")
        app = setup.one(kit.runner.do(kit.config, "apps", "get", app_id))
        require(app.get("id") == app_id and setup.digest(contract.stage_origin(app.get("default_ingress"),
                kit.production["default_ingress_sha256"])) == state["origin_sha256"], "restore-journal-app")
        if any(app.get(key) for key in ("pinned_deployment", "pending_deployment", "in_progress_deployment")):
            return "transition-unresolved", common.sha256_value(app)
        active = app.get("active_deployment") or {}
        require(setup.canonical_uuid(active.get("id")) and active.get("phase") == "ACTIVE", "restore-journal-deployment")
        dep = setup.one(kit.runner.do(kit.config, "apps", "get-deployment", app_id, active["id"]))
        material = contract.spec_fingerprint(app.get("spec"))
        require(dep.get("id") == active["id"] and dep.get("phase") == "ACTIVE" and
                contract.spec_fingerprint(dep.get("spec")) == material and
                ("spec" not in active or contract.spec_fingerprint(active["spec"]) == material), "restore-journal-app-drift")
        identity = setup.digest(active["id"])
        observation = (identity, material, app.get("updated_at"))
        if identity == plan["deployment_id_sha256"] and material == binding["source_spec"]:
            if ack and component_public_spec is not None:
                return "component-response-recorded-source-still-active", observation
            return ("source-still-active-outcome-unknown" if attempted else "prepared-source-active"), observation
        if attempted and identity != plan["deployment_id_sha256"] and (
                material == binding["target_spec"] or (ack and material == ack["accepted_spec"])):
            require(setup.do_app.migration_succeeded(dep, job_name=common.PRE_DEPLOY_JOB,
                    web_digest=plan["images"]["web"]), "restore-journal-migration")
            if ack is None:
                return "exact-target-active-attribution-unconfirmed", observation
            require(ack["deployment_sha256"] == identity, "restore-journal-competing-deployment")
            require(material == ack["accepted_spec"], "restore-journal-app-drift")
            status = "acknowledged-exact-target-active" if material == binding["target_spec"] else "acknowledged-target-active-urls-unverified"
            return status, observation
        if (component_public_spec is not None and identity != plan["deployment_id_sha256"]
                and common.sha256_value(contract.projection(app["spec"])) == component_public_spec):
            if ack:
                require(identity == ack["deployment_sha256"], "restore-journal-competing-deployment")
                return "component-acknowledged-deployment-spec-changed", observation
            return "component-public-topology-active-secrets-and-attribution-unconfirmed", observation
        return "changed-state-unresolved", observation

    @staticmethod
    def ordinary_handoff(handoff, deployment_digest, spec_digest):
        return {"schema_version": 1, "fingerprints": handoff["fingerprints"],
                "restored_deployment_sha256": deployment_digest, "restored_spec_sha256": spec_digest,
                "source_images": handoff["source_images"]}

    def reconcile(self):
        def optional_record(path):
            if not path.exists():
                return None
            record = self.read(path)
            require(isinstance(record, dict), "restore-journal-record")
            return record

        def records():
            return [self.read(self.journal), optional_record(self.attempt), optional_record(self.ack)]

        saved = records()
        binding, attempt, ack = saved
        require(common.sha256_value(binding) == self.review, "restore-journal-drift")
        attempted = attempt is not None
        component_public_spec = None
        if attempted:
            target_spec, component_public_spec = self.observed_component_target(binding, attempt)
            binding = dict(binding, target_spec=target_spec)
        require(ack is None or (attempted and set(ack) == {"review_sha256", "deployment_sha256", "accepted_spec"} and
                ack.get("review_sha256") == self.review and
                all(isinstance(ack.get(key), str) and setup.SHA.fullmatch(ack[key]) for key in ("deployment_sha256", "accepted_spec"))),
                "restore-response")
        first = self.observe(binding, attempted, ack, component_public_spec)
        require(first == self.observe(binding, attempted, ack, component_public_spec), "restore-journal-observation-changed")
        require(common.canonical_payload_bytes(records()) == common.canonical_payload_bytes(saved)
                and self.read(self.kit.state_path) == self.kit.state, "restore-journal-observation-changed")
        status, observation = first
        result = self.report(status)
        if status in ("acknowledged-exact-target-active", "acknowledged-target-active-urls-unverified"):
            result.update(restored_deployment_sha256=observation[0], restored_spec_sha256=observation[1])
            handoff = attempt["component_handoff"]
            if handoff["preflight"].get("authority") == "staging-owner":
                result["ordinary_stage_restore"] = self.ordinary_handoff(handoff, observation[0], observation[1])
                result["required_final_postgres_id_sha256"] = binding["plan"]["source_postgres_id_sha256"]
                return result
            inputs = restore_preflight_receipt.dispatch_inputs(handoff["fingerprints"], handoff["preflight"]["fingerprints_sha256"])
            observation_input = {"preflight_run_id": handoff["preflight"]["run_id"],
                                 "restored_deployment_sha256": observation[0], "restored_spec_sha256": observation[1]}
            result["archive_dispatch_inputs"] = dict(inputs, mode="stage-restore-observe",
                restore_observation=common.canonical_payload_bytes(observation_input).decode("ascii"))
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "submit-owner-component", "reconcile"))
    for name in ("doctl-config", "target", "images", "private-file"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("team-sha256", "restored-postgres-id", "review-sha256"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--fork-har", type=Path)
    parser.add_argument("--fork-har-sha256")
    parser.add_argument("--drill-started-at")
    parser.add_argument("--proposed-stage-target", type=Path)
    parser.add_argument("--exclusive-maintenance-window", action="store_true")
    parser.add_argument("--component-preflight-receipt", type=Path)
    parser.add_argument("--component-preflight-receipt-sha256")
    parser.add_argument("--component-proposal-sha256")
    args = parser.parse_args(argv)
    try:
        audit = (args.fork_har, args.fork_har_sha256, args.drill_started_at)
        component = (args.component_preflight_receipt, args.component_preflight_receipt_sha256, args.component_proposal_sha256)
        submit = args.command == "submit-owner-component"
        require(all(component) if submit else all(v is None for v in component), "restore-component-journal-arguments")
        if args.command == "reconcile":
            require(not any((*audit, args.proposed_stage_target, args.exclusive_maintenance_window)), "restore-journal-arguments")
        else:
            require(all((*audit, args.proposed_stage_target)) and submit == args.exclusive_maintenance_window, "restore-journal-arguments")
        kit = setup.Setup(setup.Runner(), setup.private_path(args.doctl_config), setup.object_json(args.target.read_bytes()),
                          setup.object_json(args.images.read_bytes()), setup.private_path(args.private_file))
        switch = Switch(kit, args.team_sha256, args.restored_postgres_id, args.review_sha256)
        options = dict(fork_audit=audit, proposed_stage_target=args.proposed_stage_target)
        if args.command == "prepare":
            result = switch.prepare(**options)
        elif submit:
            result = switch.submit_owner_component(*component, **options, maintenance_window=args.exclusive_maintenance_window)
        else:
            result = switch.reconcile()
        print(json.dumps(result, sort_keys=True))
        observed = {"prepared", "prepared-source-active", "response-recorded", "acknowledged-exact-target-active"}
        return 0 if result["status"] in observed else 2
    except (setup.Refused, common.ReleaseError) as exc:
        code = exc.code if isinstance(exc, common.ReleaseError) else str(exc)
        print("staging-restore: refused: " + code, file=sys.stderr)
    except Exception:
        print("staging-restore: refused: inspect the private journal", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
