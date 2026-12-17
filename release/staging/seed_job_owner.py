"""The staging owner's documented maintenance protocol for the temporary seed job."""
import os
from contextlib import contextmanager
from pathlib import Path
import time

import reset
import setup
import stage_fixture
import ship_common as common


class OwnerWindow:
    def __init__(self, installation, private_state, window_id, confirmed):
        setup.require(confirmed is True and setup.canonical_uuid(window_id), "owner-window-confirmation")
        self.op = installation
        self.source = setup.private_path(private_state, installation.runner.root)
        setup.require(self.source.is_file() and self.source.parent == installation.directory, "owner-state-custody")
        self.window_id, self.marker = window_id, "seed:" + window_id

    def validate_state(self, raw, registration):
        """Remove only this operation's marker when checking the original private-state digest."""
        state = dict(raw)
        setup.require(state.get("pending_operation") == self.marker, "owner-marker-lost")
        if registration["pending_present"]:
            state["pending_operation"] = registration["prior_pending"]
        else:
            del state["pending_operation"]
        self.verify_target(state)
        setup.require(common.sha256_value(state) == registration["state_sha256"], "owner-state-drift")
        return state

    def verify_target(self, state):
        scope = self.op.surface
        target = stage_fixture.export_target(state, scope.pins, scope.production, scope.template)
        setup.require(common.canonical_payload_bytes(target) == common.canonical_payload_bytes(scope.target),
                      "canonical-state-target-drift")

    def registration(self):
        registration = self.op.saved("owner")
        setup.require(registration["operator_sha"] == self.op.runner.git("rev-parse", "HEAD") and
                      registration["window"]["id"] == self.window_id and registration["source"] == str(self.source),
                      "registered-operator-changed")
        return registration

    @contextmanager
    def local_phase(self):
        # This interoperates with reset.py. An interrupted process may leave reset.lock.
        # The owner must reconcile its provenance and confirm no process holds it before recovery.
        reset.read_private(self.source, self.op.runner)
        path = self.source.parent / "reset.lock"
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            self.op.runner.release_idle()
            yield
        finally:
            path.unlink()

    def register(self, client, deadline):
        setup.require(type(deadline) is int and time.time() < deadline, "future-deadline-required")
        raw = reset.read_private(self.source, self.op.runner)
        previous = self.op.previous
        if self.op.path("owner").exists():
            registration = self.registration()
            setup.require(registration["window"]["stop_collection"] == deadline and
                          registration["window"]["id"] == self.window_id and registration["source"] == str(self.source),
                          "existing-owner-window-differs")
            if raw.get("pending_operation") == self.marker:
                self.validate_state(raw, registration)
                if previous:
                    setup.require(client.allow_put is False and common.sha256_value(client.history()) ==
                                  registration["history_sha256"], "successor-history-drift")
                return
            setup.require(common.sha256_value(raw) == registration["state_sha256"], "owner-state-drift")
        else:
            setup.require(not raw.get("pending_operation") and not self.op.path("install-intent").exists(),
                          "owner-operation-already-pending")
            self.verify_target(raw)
            registration = {"window": {"id": self.window_id, "opens": int(time.time()), "stop_collection": deadline,
                            "custody": str(self.op.directory)}, "source": str(self.source),
                            "operator_sha": self.op.runner.git("rev-parse", "HEAD"),
                            "state_sha256": common.sha256_value(raw), "pending_present": "pending_operation" in raw,
                            "prior_pending": raw.get("pending_operation")}
        setup.require(not self.op.path("cleanup").exists(), "installation-already-closed")
        if previous:
            setup.require(client.allow_put is False and registration["state_sha256"] == previous["state_sha256"],
                          "successor-original-drift")
            registration["previous_sha256"] = previous["commitment"]
            history = client.history()
            current = common.sha256_value(history)
            if "history_sha256" in registration:
                setup.require(registration["history_sha256"] == current, "successor-history-drift")
            else:
                registration["history_sha256"] = current
            setup.require(previous["history_sha256"] in (None, current), "successor-history-drift")
        self.op.prepare(client)
        baseline = common.sha256_value(self.op.saved("baseline"))
        if "baseline_sha256" in registration:
            setup.require(registration["baseline_sha256"] == baseline, "registered-baseline-drift")
        else:
            registration["baseline_sha256"] = baseline
        self.op.runner.health(self.op.surface.target["origin"])
        live = self.op.surface.read(client)
        self.op.surface.original(live)
        if previous:
            setup.require(baseline == previous["baseline_sha256"] and live == self.op.baseline(),
                          "successor-baseline-drift")
            setup.require(live["deployment"] in history and client.history() == history, "successor-history-drift")
            fresh = self.op.reopen(self.source, self.window_id)
            setup.require(fresh.prefix == self.op.prefix and fresh.previous == previous, "successor-custody-drift")
        self.op.runner.release_idle()
        setup.require(common.sha256_value(reset.read_private(self.source, self.op.runner)) == registration["state_sha256"],
                      "owner-state-drift")
        if not self.op.path("owner").exists():
            setup.require(time.time() < deadline, "future-deadline-required")
            self.op.publish("owner", registration)
        setup.require(time.time() < deadline, "future-deadline-required")
        setup.save_private(self.source, {**raw, "pending_operation": self.marker})
        self.validate_state(reset.read_private(self.source, self.op.runner), registration)

    @contextmanager
    def hold(self, key, phase, *, allow_unused_original=False):
        registration = self.registration()
        setup.require(key == self.op.key and phase in {"install", "remove"} and
                      registration["source"] == str(self.source) and registration["window"]["id"] == self.window_id,
                      "owner-window-drift")
        raw = reset.read_private(self.source, self.op.runner)
        if allow_unused_original and not raw.get("pending_operation"):
            setup.require(phase == "remove" and not self.op.path("install-intent").exists() and
                          common.sha256_value(raw) == registration["state_sha256"], "unmarked-original-drift")
            self.verify_target(raw)
        else:
            self.validate_state(raw, registration)
        self.op.runner.release_idle()
        yield registration["window"]

    def recheck_install(self, window, before, intent=None):
        """Check every window after provider history and again at the transport boundary."""
        initial = self.op.install_snapshot(self.source)
        registration = self.registration()
        setup.require(common.canonical_payload_bytes(registration["window"]) == common.canonical_payload_bytes(window),
                      "owner-window-drift")
        self.validate_state(reset.read_private(self.source, self.op.runner), registration)
        self.op.check_install_slot(self.source, registration, before, intent)
        setup.require(self.op.install_snapshot(self.source) == initial, "installation-file-drift")

    def finish(self):
        registration = self.registration()
        setup.require(registration["window"]["id"] == self.window_id and registration["source"] == str(self.source) and
                      self.op.saved("cleanup")["result"] in {"original-spec-and-health-verified", "provider-return-original-and-health-verified",
                                                            "no-submission-original-and-health-verified"},
                      "owner-cleanup-missing")
        raw = reset.read_private(self.source, self.op.runner)
        if raw.get("pending_operation") == self.marker:
            original = self.validate_state(raw, registration)
            self.op.runner.release_idle()
            self.op.require_no_rejection()
            setup.save_private(self.source, original)
        setup.require(common.sha256_value(reset.read_private(self.source, self.op.runner)) == registration["state_sha256"],
                      "owner-final-state-drift")

    def cancel_before_install(self, client):
        setup.require(client.allow_put is False, "read-only-reconciliation-required")
        before = self.op.baseline()
        with self.hold(self.op.key, "remove", allow_unused_original=True) as window:
            history = self.op.no_submission_history(before, window)
            expected = self.op.expected_history if history is None else common.sha256_value(history)
            if expected is not None:
                setup.require(common.sha256_value(client.history()) == expected, "unused-history-drift")
            first = self.op.surface.read(client)
            setup.require(common.canonical_payload_bytes(first) == common.canonical_payload_bytes(before), "unused-original-drift")
            self.op.runner.health(self.op.surface.target["origin"])
            setup.require(common.canonical_payload_bytes(self.op.surface.read(client)) == common.canonical_payload_bytes(before) and
                          self.op.no_submission_history(before, window) == history, "unused-original-drift")
            if expected is not None:
                setup.require(common.sha256_value(client.history()) == expected, "unused-history-drift")
            receipt = {**self.op.key, "result": "no-submission-original-and-health-verified",
                       "deployment_sha256": common.sha256_text(before["deployment"])}
            try:
                self.op.publish("cleanup", receipt)
            except FileExistsError:
                setup.require(self.op.saved("cleanup") == receipt, "cleanup-receipt-drift")
        self.finish()

    def execute(self, command, client, deadline=None):
        with self.local_phase():
            self.op = self.op.reopen(self.source, self.window_id)
            if command == "reserve":
                return self.register(client, deadline)
            self.registration()
            if command == "cancel-before-install":
                if self.op.path("cleanup").exists():
                    setup.require(self.op.saved("cleanup")["result"] == "no-submission-original-and-health-verified",
                                  "install-may-have-been-submitted")
                    self.op.no_submission_history(self.op.baseline(), self.registration()["window"])
                    return self.finish()
                return self.cancel_before_install(client)
            if command in {"install", "remove"}:
                return self.op.change(command, client, self)
            if command in {"recover-install", "recover-remove"}:
                return self.op.reconcile(command.removeprefix("recover-"), client, self)
            if command in {"observe", "close-observation"}:
                with self.hold(self.op.key, "remove"):
                    return self.op.result(client, close=command == "close-observation")
            setup.require(command in {"finish", "finish-provider-return"}, "unknown-owner-command")
            if command == "finish-provider-return":
                if self.op.path("cleanup").exists():
                    setup.require(self.op.saved("cleanup")["result"] == "provider-return-original-and-health-verified",
                                  "different-cleanup-receipt")
                else:
                    self.op.confirm_provider_return(client, self)
            else:
                self.op.confirm_cleanup(client)
            self.finish()
