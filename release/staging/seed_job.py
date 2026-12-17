"""Owner-operated staging seed diagnostic. Mutations require a maintained staging maintenance window."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import copy
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import hashlib
import sys
import time
import urllib.error
import zlib

import reset
import setup
import do_app
import release_record
import ship_common as common
import stage
import stage_contract as contract
import stage_fixture
import seed_job_output
import seed_job_archive
import seed_job_frame
import seed_job_owner

require = setup.require
SOURCE = "d3b0853cb90d49f4bae408d958489b3cb52209e4"
RELEASE = "prod-20261204T033413Z-d3b0853c"
MANIFEST = "2039e13af43d12db0ebd3ef56d5bfbed7e8a32361a12d9f685d1c4f215c9028b"
WEB = "sha256:16fe9650d381192c55aa2a7216d8e1acdc0b531f17c17c30f7206bd866b1b3b9"
# The ordinary protected staging job logs and verified release terminal bind
# this canonical staging receipt. Four separate infrastructure fingerprints
# remain in owner custody; this commitment fixes their original combination.
STAGE_RECEIPT = "a62c74ebfabadf7f16fd33f1e379194da06b2acd2e09a390c81b408607c3a95d"
ORIGINAL_BINDING = "d050c3833796f0317ff755c96a2d8528f8497ae341691712aba822289c29d379"
NAME = "stage2-seed-diagnostic"
COMMAND = seed_job_frame.COMMAND
# Keep the existing 1,000-deployment bound independent of the request size.
HISTORY_PAGE_SIZE = 45
HISTORY_LIMIT = 1000
HISTORY_PAGES = (HISTORY_LIMIT + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE
encoded = common.canonical_payload_bytes


def job(window_id):
    require(setup.canonical_uuid(window_id), "job-window-id")
    return {"name": NAME, "kind": "POST_DEPLOY", "instance_count": 1,
            "instance_size_slug": "apps-s-1vcpu-0.5gb", "run_command": COMMAND,
            "image": contract.selector(common.IMAGE_REPOSITORY["web"] + "@" + WEB),
            "envs": [{"key": "WHATOMATE_DATABASE__URL", "scope": "RUN_TIME", "type": "GENERAL",
                      "value": "${staging-owner.DATABASE_PRIVATE_URL}"},
                     {"key": "WHATOMATE_APP__ENVIRONMENT", "scope": "RUN_TIME", "type": "GENERAL", "value": "staging"},
                     {"key": seed_job_frame.WINDOW_ENV, "scope": "RUN_TIME", "type": "GENERAL", "value": window_id}]}


def original_binding(target, deployment_sha256):
    common.require_sha256(deployment_sha256, "invalid-original-deployment")
    return common.sha256_value({"release_manifest": MANIFEST,
                                "resource_id_sha256": {key: common.sha256_text(target[key]) for key in
                                                       ("postgres_id", "valkey_id", "vpc_id")},
                                "staging_deployment_sha256": deployment_sha256})


def verify_original(target, deployment_sha256):
    require(original_binding(target, deployment_sha256) == ORIGINAL_BINDING, "original-resource-changed")
    return deployment_sha256


def custody_prefix():
    return "seed-" + ORIGINAL_BINDING + "-"


def reviewed_rejection_pin():
    """Only a reviewed source change can bind a private predecessor document."""
    return "ac098857b63eb1c9c5ac9559498682a56640f58fc4c9abbdf1d2c3269e45fc75"


def predecessor_required():
    # A missing or damaged document cannot restore first-installation mode.
    return reviewed_rejection_pin() is not None


_REVIEW_DOMAIN = b"ReReply/staging/seed/first-rejection/v1\x00"
_REVIEW_LIMIT = 16 * 1024


def _protected_review_bytes(op):
    """Check the designated private object before, during and after bounded reads."""
    path = op.directory / "reviewed-closure.json"

    def identity(s, directory=False):
        require(not getattr(s, "st_file_attributes", 0) & 0x400 and s.st_ino != 0, "review-identity")
        if directory:
            require(stat.S_ISDIR(s.st_mode), "review-parent")
            return s.st_dev, s.st_ino
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and 0 < s.st_size <= _REVIEW_LIMIT,
                "review-length")
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns

    def snapshot():
        require(setup.private_path(path, op.runner.root) == path, "review-location")
        return identity(path.parent.lstat(), True), identity(path.lstat())

    before = snapshot()
    setup.check_private_state(path, op.runner)
    require(snapshot() == before, "review-drift")

    def opening(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=opening) as stream:
        def unchanged():
            require(identity(os.fstat(stream.fileno())) == before[1] and snapshot() == before,
                    "review-replaced")
        unchanged()
        raw = stream.read(_REVIEW_LIMIT + 1)
        require(len(raw) == before[1][2], "review-length")
        unchanged()
        setup.check_private_state(path, op.runner)
        unchanged()
    require(snapshot() == before, "review-drift")
    return raw


def _checked_private_review(op, commitment):
    def digest(value):
        return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None

    binding = reviewed_rejection_pin()
    require(digest(binding), "unreviewed-rejection")
    raw = _protected_review_bytes(op)
    require(common.sha256_bytes(_REVIEW_DOMAIN + raw) == binding, "review-binding")
    data = common.loads_strict(raw, code="review-json")
    require(common.canonical_file_bytes(data) == raw and type(data) is dict and set(data) == {
        "schema", "nonce", "commitment", "transfer", "event", "coverage", "reports",
        "history_count", "disabled_resolver_sha256"}, "review-shape")
    require(type(data["schema"]) is int and data["schema"] == 1 and digest(data["nonce"])
            and data["nonce"] != "0" * 64 and data["commitment"] == commitment
            and type(data["history_count"]) is int and 0 < data["history_count"] <= HISTORY_LIMIT
            and digest(data["disabled_resolver_sha256"]), "review-subject")
    event, coverage, reports = data["event"], data["coverage"], data["reports"]
    require(type(reports) is dict and set(reports) == {
        "subject_check", "deployment_check", "signed_observation", "portal_summary"}
        and all(digest(x) for x in reports.values()), "review-reports")
    hashes = {"case_sha256", "decision_sha256", "original_board_sha256", "incident_sha256",
              "subject_sha256", "app_sha256", "superseded_deployment_sha256", "prior_reader_sha256"}
    require(type(event) is dict and set(event) == hashes | {
        "case", "issued", "cleanup_utc", "updated_utc", "original_utc",
        "support_attribution", "support_excludes_later_queue"}
        and all(digest(event[k]) for k in hashes) and type(event["issued"]) is int
        and event["issued"] > 0 and type(event["case"]) is str and event["case"]
        and all(type(event[k]) is str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", event[k])
                for k in ("cleanup_utc", "updated_utc", "original_utc"))
        and type(event["support_attribution"]) is str and event["support_attribution"]
        and type(event["support_excludes_later_queue"]) is bool,
        "review-event")
    require(type(coverage) is dict and set(coverage) == {
        "from_utc", "through", "reviewed", "unresolved", "conflicting_write",
        "outstanding_operation", "event_assessment", "scope"}
        and type(coverage["from_utc"]) is str and coverage["from_utc"]
        and coverage["through"] == "independent-readback-under-continuing-exclusion"
        and coverage["reviewed"] == ["original-rejection", "later-event", "direct-clients-and-console",
            "access-changes", "setup-and-canaries", "exported-inputs", "automation",
            "dispatch-approval-rerun", "provider-rollouts-and-queues", "database-bindings"]
        and coverage["unresolved"] == [] and coverage["conflicting_write"] is False
        and coverage["outstanding_operation"] is False
        and coverage["event_assessment"] == "accept-only-the-observed-timestamp-difference"
        and coverage["scope"] == "exclusive-local-recovery-only", "review-coverage")
    return data


def private_review(op, commitment):
    try:
        return _checked_private_review(op, commitment)
    except Exception:
        # Never include the filename, record contents, ACL details or parsing exception.
        raise setup.Refused("private-review-unavailable") from None


def successor_baseline(op, record, baseline, intent, originals, first, history, commitment, private):
    """Carry one reviewed metadata timestamp only into the next baseline commitment."""
    anchor = private["transfer"]
    event = private["event"]
    dig = common.sha256_value
    subject = dict(operator=record["operator_sha"], window_sha256=dig(record["window"]),
                   intent_sha256=dig(intent), issued=intent["issued"], history_sha256=history,
                   history_count=len(intent["history"]), original_sha256=originals,
                   state_sha256=record["state_sha256"], baseline_sha256=record["baseline_sha256"],
                   target_sha256=dig(op.surface.target), **op.key)
    require(type(anchor) is dict and set(anchor) == {"board_sha256", "observed_literal", "readback_sha256"}
            and all(type(anchor[k]) is str and re.fullmatch("[0-9a-f]{64}", anchor[k])
                    for k in ("board_sha256", "readback_sha256")), "cleanup-transfer-review")
    require(op.prefix == custody_prefix() and dig(subject) == event["subject_sha256"]
            and subject["app_sha256"] == event["app_sha256"] and subject["issued"] == event["issued"]
            and record["prior_pending"] in (None, "")
            and (record["pending_present"] or record["prior_pending"] is None), "cleanup-transfer-binding")
    active = common.sha256_text(baseline["deployment"])
    former = event["superseded_deployment_sha256"]
    require(len(intent["history"]) == private["history_count"] and active == subject["prior_deployment_sha256"] and former != active
            and sum(common.sha256_text(entry) == former for entry in intent["history"]) == 1,
            "cleanup-transfer-deployments")
    original = event["original_utc"]
    updated = event["updated_utc"]
    observed = anchor["observed_literal"]
    require(type(baseline) is dict and set(baseline) == {"deployment", "spec", "updated"} and
            dig(dict(op.key, original=baseline)) == record["baseline_sha256"] and
            baseline["updated"] in (original, original[:-1] + "+00:00") and
            observed in (updated, updated[:-1] + "+00:00") and observed != baseline["updated"],
            "cleanup-transfer-timestamp")
    projected = dict(baseline, updated=observed)
    expected = dig(dict(op.key, original=projected))
    board = anchor["board_sha256"]
    note = dict(event=event, coverage=private["coverage"], reports=private["reports"], board_sha256=board,
                active_sha256=active, original_literal=baseline["updated"], observed_literal=observed,
                observed_surface_sha256=dig(projected))
    cleanup = dict(note, review_evidence_sha256=common.sha256_bytes(common.canonical_file_bytes(note)))
    del cleanup["board_sha256"]
    review = dict(case_sha256=event["case_sha256"], decision_sha256=event["decision_sha256"],
                  subject=subject, authority="exclusive-local-recovery", board_sha256=board, cleanup=cleanup)
    require(first["review_sha256"] == dig(review) and first["resolver_sha256"] not in (
            event["prior_reader_sha256"], private["disabled_resolver_sha256"]),
            "cleanup-transfer-pair")
    # A separate private source review must bind the independently confirmed final
    # six bytesets, resolver, review, restored owner state and projected baseline.
    readback = dict(commitment=commitment, review_sha256=dig(review), resolver_sha256=first["resolver_sha256"],
                    subject_sha256=dig(subject), history_sha256=history, state_sha256=record["state_sha256"],
                    baseline_sha256=record["baseline_sha256"], next_baseline_sha256=expected)
    require(dig(readback) == anchor["readback_sha256"], "cleanup-transfer-readback")
    # Preserve the resolver's namespace checks while permitting assigned later slots.
    # window_records checks their numbering, check_install_slot checks the final set.
    names = set()
    for path in op.directory.iterdir():
        name = path.name.casefold()
        require(not name.startswith((".stage-export-", ".staging-")), "cleanup-interrupted-write")
        if name.startswith("seed-"):
            require(path.name == name and name.startswith(op.prefix), "cleanup-foreign-slot")
            tail = name[len(op.prefix):]
            number, sep, _ = tail.partition("-")
            if not (sep and number.isdecimal() and int(number) > 1 and str(int(number)) == number):
                names.add(tail)
    require(names == set(originals) | {"install-rejection.json", "rejection-closed.json"},
            "cleanup-first-slot")
    return expected


def window_records(source, runner, identity):
    """Use the original files for window one. Each later slot follows a retained owner."""
    prefix = custody_prefix()
    slots = {}
    for path in source.parent.iterdir():
        if not path.name.casefold().startswith(prefix):
            continue
        require(path.name == path.name.casefold(), "window-record-case")
        name = path.name[len(prefix):]
        number, sep, rest = name.partition("-")
        slot = 1
        if number.isdecimal() and sep:
            slot = int(number)
            require(slot > 1 and str(slot) == number, "window-slot-invalid")
            name = rest
        slots.setdefault(slot, set()).add(name)
    require(not slots or len(slots) == max(slots), "window-record-gap")
    earlier = []
    seen = set()
    for slot in range(1, len(slots) + 2):
        current = prefix if slot == 1 else prefix + str(slot) + "-"
        files = slots.get(slot, set())
        if "owner.json" not in files:
            require(slot >= len(slots) and files <= {"baseline.json"}, "window-owner-missing")
            return earlier, current, None
        record = reset.read_private(source.parent / (current + "owner.json"), runner)
        prior_id = record["window"]["id"]
        require(setup.canonical_uuid(prior_id) and prior_id not in seen, "window-identity-drift")
        if prior_id == identity:
            return earlier, current, record
        seen.add(prior_id)
        earlier.append((current, record, files))
    raise setup.Refused("window-record-gap")


def prior_deployment(target, custody, runner, archive):
    if archive is None:
        # A prior inspection may supply the immutable deployment while the
        # original hosted artifact is offline, including during cleanup.
        path = custody / (custody_prefix() + "baseline.json")
        require(path.is_file(), "original-staging-receipt-required")
        baseline = reset.read_private(path, runner)
        expected = baseline["prior_deployment_sha256"]
        require(common.sha256_text(baseline["original"]["deployment"]) == expected, "original-baseline-drift")
    else:
        require(archive.is_file() and not archive.is_symlink() and archive.stat().st_size <= reset.MAX_PRIVATE,
                "staging-receipt-file")
        with archive.open("rb") as source:
            raw = source.read(reset.MAX_PRIVATE + 1)
        require(len(raw) <= reset.MAX_PRIVATE, "staging-receipt-file")
        envelope = common.loads_strict(raw, code="input-invalid:staging-receipt")
        receipt = contract.validate_receipt(envelope["receipt"])
        require(common.sha256_bytes(contract.receipt_bytes(receipt)) == STAGE_RECEIPT and
                receipt["candidate_source_sha"] == SOURCE and receipt["candidate_images"]["web"] == WEB and
                receipt["app_id_sha256"] == common.sha256_text(target["app_id"]) and
                receipt["ingress_sha256"] == common.sha256_text(target["origin"]), "original-staging-receipt-drift")
        expected = receipt["candidate_deployment_sha256"]
    return verify_original(target, expected)


def verify_subject(runner, target, *, existing_installation=False):
    require(not runner.git("status", "--porcelain", "--untracked-files=all"), "checkout-dirty")
    head = runner.git("rev-parse", "HEAD")
    remote = setup.object_json(runner.run(["gh", "api", "--hostname", "github.com", f"repos/{setup.REPOSITORY}/commits/main"]))
    tip = runner.git("rev-parse", "origin/main")
    require(tip == remote.get("sha"), "stale-main-reference")
    if existing_installation:
        # OwnerWindow additionally checks HEAD against the exact clean main saved at reserve.
        # Later ordinary main commits cannot require new operator code for an existing inverse.
        runner.git("merge-base", "--is-ancestor", head, tip)
    else:
        require(head == tip, "checkout-not-current-main")
    gh = setup.LocalGh(runner)
    entry = setup.signed_product(runner, tip, tag=RELEASE if existing_installation else None)
    require((entry.release, entry.sha, entry.manifest_sha256, entry.images["web"]) ==
            (RELEASE, SOURCE, MANIFEST, WEB), "signed-release-changed")
    workflow = ".github/workflows/staging-images.yml"
    for key in ("graph_stub", "bootstrap"):
        binding = target[key]
        source = binding["source_sha"]
        runner.git("merge-base", "--is-ancestor", source, head)
        gh._verify("oci://" + binding["image"], gh.signer_flags(workflow, source, source, release_record.SLSA_PREDICATE),
                   gh.signer_identity(workflow, source, source), code="attestation-unverified:staging-image")
    return entry.images


def verify_baseline(spec, target, template, images):
    require(images["web"] == WEB, "signed-web-changed")
    contract.validate_spec(spec, target, template, images)
    for component in spec["services"] + spec["jobs"]:
        for variable in component.get("envs", []):
            if variable.get("type") == "SECRET":
                # The API's encrypted EV token can be resubmitted only to this app.
                # Preserve it exactly; a mask, placeholder or cleartext cannot be a replayable baseline.
                value = variable.get("value")
                require(type(value) is str and re.fullmatch(r"EV\[1:[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+\]", value),
                        "private-baseline-unreplayable")


def installed(base, window_id):
    desired = copy.deepcopy(base)
    require([item.get("name") for item in desired["jobs"]] == [common.PRE_DEPLOY_JOB], "original-job-inventory")
    desired["jobs"].append(job(window_id))
    return desired


def same(left, right, code):
    require(encoded(left) == encoded(right), code)


def same_spec(observed, expected, code):
    # Only the added job can acquire the ordinary provider's omitted defaults.
    # Existing components and all private leaves keep their original representation.
    spec = copy.deepcopy(observed)
    for item in spec.get("jobs", []):
        if item.get("name") == NAME:
            image = item.get("image", {})
            if "deploy_on_push" not in image or image["deploy_on_push"] == {}:
                image["deploy_on_push"] = {"enabled": False}
            for env in item.get("envs", []):
                env.setdefault("type", "GENERAL")
                env.setdefault("scope", "RUN_TIME")
    same(spec, expected, code)


class SeedClient(stage.StageClient):
    """Only the pinned app's unfiltered, bounded deployment history extends the ordinary GET surface."""
    def send_once(self, spec, deadline, *, record_expiry=None, check_install=None):
        if deadline is None:
            return self.put_app_once(spec)
        original = self._opener

        class Deadline:
            def open(self, request, timeout):
                require(request.get_method() == "PUT", "staging-writer-capability")
                # The intent is already durable. Conflicting evidence keeps it held.
                require(callable(check_install), "missing-install-guard")
                check_install()
                if time.time() >= deadline:
                    if record_expiry is not None:
                        record_expiry()
                    raise setup.Refused("installation-expired-before-send")
                return original.open(request, timeout=timeout)

        self._opener = Deadline()
        try:
            return self.put_app_once(spec)
        finally:
            self._opener = original

    def history_path(self, page):
        return f"{self.app_path}/deployments?page={page}&per_page={HISTORY_PAGE_SIZE}"

    def component_archives(self, identity):
        require(setup.canonical_uuid(identity) and not self.allow_put, "staging-archive-scope")
        return self._get(self.deployment_path(identity) + "/components/" + NAME + "/logs?type=DEPLOY&follow=false", "staging-job-archive")

    def _url(self, path):
        if re.fullmatch(re.escape(self.app_path) + r"/deployments/([a-f0-9-]{36})/components/" + NAME + r"/logs\?type=DEPLOY&follow=false", path):
            require(setup.canonical_uuid(path.split("/")[5]), "staging-archive-deployment")
            return common.API_ORIGIN + path
        if path in {self.history_path(page) for page in range(1, HISTORY_PAGES + 1)}:
            return common.API_ORIGIN + path
        return super()._url(path)

    def history(self):
        ids = set()
        total = None
        for page in range(1, HISTORY_PAGES + 1):
            current = self._get(self.history_path(page), "staging-deployment-history")
            rows, count = current["deployments"], current["meta"]["total"]
            require(type(rows) is list and len(rows) <= HISTORY_PAGE_SIZE and type(count) is int and
                    0 < count <= HISTORY_LIMIT and (total is None or count == total), "deployment-history-incomplete")
            total = count
            for row in rows:
                identity = row["id"]
                require(setup.canonical_uuid(identity) and identity not in ids, "deployment-history-duplicate")
                ids.add(identity)
            following = current.get("links", {}).get("pages", {}).get("next")
            if following is None:
                require(len(ids) == total, "deployment-history-incomplete")
                return sorted(ids)
            require(following == common.API_ORIGIN + self.history_path(page + 1) and
                    len(rows) == HISTORY_PAGE_SIZE and len(ids) < total, "deployment-history-pagination")
        raise setup.Refused("deployment-history-limit")


class Surface:
    def __init__(self, target, template, pins, production, images, original_deployment):
        self.target = contract.validate_target(target, pins, production, template)
        self.original_deployment = verify_original(target, original_deployment)
        self.template, self.pins, self.production, self.images = template, pins, production, images

    def read(self, client, *, installation=None):
        observations = []
        for _ in range(2):
            contract.validate_inventory(**client.inventory(), target=self.target, pins=self.pins, production=self.production)
            app = do_app.app_object(client.get_app())
            require(app["id"] == self.target["app_id"] and app["default_ingress"] == self.target["origin"], "staging-app-changed")
            do_app.no_transition(app)
            identity = do_app.active_id(app)
            dep = do_app.deployment_object(client.get_deployment(identity))
            require(dep.get("id") == identity and dep.get("phase") == "ACTIVE", "staging-deployment-changed")
            if installation is not None and identity == installation["original"]["deployment"]:
                # A failed hook can leave the attempted spec desired and the original
                # deployment active. Prove the exact failed deployment before cleanup.
                historical = do_app.deployment_object(client.get_deployment(installation["to"]))
                require(historical.get("id") == installation["to"] and historical.get("phase") in {"ERROR", "CANCELED"},
                        "installation-not-terminal")
                same_spec(historical.get("spec"), installation["candidate"], "failed-install-drift")
                same(dep["spec"], installation["original"]["spec"], "failed-active-spec-drift")
                if not (installation.get("allow_return") is True and encoded(app["spec"]) == encoded(dep["spec"])):
                    same_spec(app["spec"], installation["candidate"], "failed-desired-spec-drift")
            else:
                same(dep["spec"], app["spec"], "desired-active-spec-differ")
            require(do_app.migration_succeeded(dep, job_name=common.PRE_DEPLOY_JOB, web_digest=WEB), "staging-migrator")
            observations.append({"deployment": identity, "updated": common.exact_string(app.get("updated_at"), "provider-invalid:stage-updated"),
                                 "spec": app["spec"]})
        same(*observations, "staging-observations-changed")
        return observations[0]

    def original(self, observed):
        require(common.sha256_text(observed["deployment"]) == self.original_deployment, "prior-staging-deployment-changed")
        verify_baseline(observed["spec"], self.target, self.template, self.images)


class Installation:
    """Owner-private, create-only custody. All controllers must use the same secured installation directory."""
    def __init__(self, directory, surface, runner):
        self.directory, self.surface, self.runner = directory, surface, runner
        self.prefix = custody_prefix()
        self.previous = None
        self.expected_history = None
        self.key = {"app_sha256": surface.pins["app_id_sha256"], "prior_deployment_sha256": surface.original_deployment,
                    "source": SOURCE, "manifest_sha256": MANIFEST}

    def checked_rejection(self, record, baseline):
        """Accept only the separately reviewed original closure. This cannot resolve an incident."""
        pin = reviewed_rejection_pin()
        require(self.prefix == custody_prefix() and type(pin) is str and re.fullmatch("[0-9a-f]{64}", pin),
                "unreviewed-rejection")
        window = record["window"]
        require(set(record) == {"window", "source", "operator_sha", "state_sha256", "pending_present",
                                "prior_pending", "baseline_sha256"} and
                record["operator_sha"] == "02a7894d97f52d722910a017cd646e5d3a67fcf6" and
                time.time() >= window["stop_collection"] and
                type(record["state_sha256"]) is str and re.fullmatch("[0-9a-f]{64}", record["state_sha256"]),
                "rejection-registration")
        intent = self.checked_intent("install", installed(baseline["spec"], window["id"]))
        same(intent["window"], window, "rejection-window")
        require(intent["from"] == baseline["deployment"], "rejection-origin")
        history = common.sha256_value(intent["history"])
        incident = self.saved("install-incident")
        same(incident, {**self.key, "phase": "install", "status": "cleanup-pending-owner-reconciliation"},
             "rejection-incident")

        def digest(name, value):
            # All six private records are published as canonical files, including the trailing LF.
            # Check the actual bytes against what was parsed before trusting the commitment.
            path = setup.private_path(self.path(name), self.runner.root)
            raw = common.canonical_file_bytes(value)
            require(path.stat().st_nlink == 1 and path.read_bytes() == raw, "rejection-file-drift")
            return common.sha256_bytes(raw)

        originals = {"owner.json": digest("owner", record),
                     "baseline.json": digest("baseline", {**self.key, "original": baseline}),
                     "install-intent.json": digest("install-intent", intent),
                     "install-incident.json": digest("install-incident", incident)}
        first = self.saved("install-rejection")
        require(type(first) is dict and all(type(first.get(k)) is str and re.fullmatch("[0-9a-f]{64}", first[k])
                for k in ("review_sha256", "resolver_sha256")), "rejection-review")
        same(first, {"schema": 1, "result": "provider-rejected", "review_sha256": first["review_sha256"],
                     "resolver_sha256": first["resolver_sha256"], "original_sha256": originals,
                     "history_sha256": history, "state_sha256": record["state_sha256"],
                     "baseline_sha256": record["baseline_sha256"]}, "rejection-receipt")
        last = self.saved("rejection-closed")
        same(last, {"schema": 1, "result": "provider-rejection-verified", "rejection_sha256": common.sha256_value(first),
                    "state_sha256": record["state_sha256"], "deployment_sha256": self.surface.original_deployment},
             "rejection-closure")
        commitment = common.sha256_value({**originals, "install-rejection.json": digest("install-rejection", first),
                                          "rejection-closed.json": digest("rejection-closed", last)})
        private = private_review(self, commitment)
        successor = successor_baseline(self, record, baseline, intent, originals, first, history, commitment, private)
        return {"commitment": commitment, "history_sha256": history, "state_sha256": record["state_sha256"],
                "baseline_sha256": successor}

    def for_window(self, source, records):
        """Validate unused reservations and the independently reviewed first rejection."""
        earlier, prefix, registration = records
        pinned = predecessor_required()
        if pinned and not earlier:
            # Allow historical access only to the checked first rejection.
            require(registration is not None and self.prefix == prefix == custody_prefix(),
                    "reviewed-predecessor-required")
            self.checked_rejection(registration, self.baseline())
        if pinned and earlier:
            require(earlier[0][0] == custody_prefix(), "reviewed-predecessor-required")
        if not earlier and self.prefix == prefix:
            return self
        scoped = copy.copy(self)
        scoped.prefix = prefix
        scoped.previous = None
        scoped.expected_history = None
        history_sha256 = None
        for name, record, files in earlier:
            prior = copy.copy(self)
            prior.prefix = name
            prior.expected_history = None
            window = record["window"]
            basic = {"owner.json", "baseline.json", "cleanup.json"}
            sentry = {"install-intent.json", "install-unsent.json"}
            rejected = (name == custody_prefix() and scoped.previous is None and
                        files == {"owner.json", "baseline.json", "install-intent.json", "install-incident.json",
                                  "install-rejection.json", "rejection-closed.json"})
            if pinned and name == custody_prefix():
                require(rejected, "reviewed-rejection-required")
            require(rejected or files == basic or files == basic | sentry, "window-not-unused")
            require(set(window) == {"id", "opens", "stop_collection", "custody"} and
                    all(type(window[k]) is int for k in ("opens", "stop_collection")) and
                    0 < window["opens"] < window["stop_collection"] and window["custody"] == str(self.directory)
                    and record["source"] == str(source) and type(record["pending_present"]) is bool and
                    not record["prior_pending"], "prior-registration-drift")
            require(record.get("previous_sha256") == (scoped.previous or {}).get("commitment"),
                    "prior-commitment-drift")
            operator = record["operator_sha"]
            require(type(operator) is str and re.fullmatch("[0-9a-f]{40}", operator), "prior-operator")
            head = self.runner.git("rev-parse", "HEAD")
            if operator != head:
                self.runner.git("merge-base", "--is-ancestor", operator, head)
            baseline = prior.baseline()
            require(record["baseline_sha256"] == common.sha256_value(prior.saved("baseline")), "prior-baseline-drift")
            if rejected:
                scoped.previous = prior.checked_rejection(record, baseline)
                history_sha256 = scoped.previous["history_sha256"]
                continue
            cleanup = prior.saved("cleanup")
            same(cleanup, {**self.key, "deployment_sha256": self.surface.original_deployment,
                           "result": "no-submission-original-and-health-verified"}, "prior-cleanup-drift")
            listed = prior.no_submission_history(baseline, window)
            if scoped.previous:
                anchor = record["history_sha256"]
                require(type(anchor) is str and re.fullmatch("[0-9a-f]{64}", anchor) and
                        history_sha256 in (None, anchor), "prior-history-drift")
                history_sha256 = anchor
            if listed is not None:
                observed = common.sha256_value(listed)
                require(history_sha256 in (None, observed), "prior-history-drift")
                history_sha256 = observed
            evidence = {"registration": record, "cleanup": cleanup}
            if listed is not None:
                evidence.update(intent=prior.saved("install-intent"), refusal=prior.saved("install-unsent"))
            if scoped.previous is not None:
                require(all(scoped.previous[k] == record[k] for k in ("baseline_sha256", "state_sha256")),
                        "prior-state-drift")
            scoped.previous = {"commitment": common.sha256_value(evidence), "history_sha256": history_sha256,
                               "state_sha256": record["state_sha256"], "baseline_sha256": record["baseline_sha256"]}
        if registration is not None:
            require(registration.get("previous_sha256") == (scoped.previous or {}).get("commitment"),
                    "window-commitment-drift")
            if scoped.previous:
                require(common.sha256_value(scoped.saved("baseline")) == registration["baseline_sha256"],
                        "successor-baseline-drift")
                scoped.expected_history = registration["history_sha256"]
                require(type(scoped.expected_history) is str and re.fullmatch("[0-9a-f]{64}", scoped.expected_history)
                        and history_sha256 in (None, scoped.expected_history), "successor-history-drift")
                require(all(registration[k] == scoped.previous[k] for k in ("state_sha256", "baseline_sha256")),
                        "successor-state-drift")
        return scoped

    def reopen(self, source, identity):
        return self.for_window(source, window_records(source, self.runner, identity))

    def install_snapshot(self, source):
        """Compare the complete local input set around the slow private reads.

        This supplements the operator's exclusive lock and the ACL checks.
        Keep the published bytes private and compare identities as well as content.
        """
        if not predecessor_required():
            return None

        def identity(st):
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_ino != 0 and
                    not getattr(st, "st_file_attributes", 0) & 0x400 and
                    0 < st.st_size <= reset.MAX_PRIVATE, "installation-file-identity")
            return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size

        def inventory():
            directory = self.directory.lstat()
            require(stat.S_ISDIR(directory.st_mode) and directory.st_ino != 0 and
                    not getattr(directory, "st_file_attributes", 0) & 0x400, "installation-directory")
            paths = {source}
            for path in self.directory.iterdir():
                name = path.name.casefold()
                if name == "reviewed-closure.json":
                    require(path.name == name, "installation-file-identity")
                    paths.add(path)
                elif name.startswith(custody_prefix()):
                    paths.add(path)
                elif name.startswith(("seed-", ".stage-export-", ".staging-")):
                    raise setup.Refused("unexpected-installation-evidence")
            stamps = {p: identity(p.lstat()) for p in paths}
            return (directory.st_dev, directory.st_ino), stamps

        try:
            start = inventory()
            content = {}
            for path, stamp in start[1].items():
                size = _REVIEW_LIMIT if path.name == "reviewed-closure.json" else reset.MAX_PRIVATE
                require(stamp[-1] <= size, "installation-file-identity")

                def opening(name, flags):
                    return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

                with open(path, "rb", opener=opening) as stream:
                    require(identity(os.fstat(stream.fileno())) == stamp, "installation-file-drift")
                    raw = stream.read(size + 1)
                    require(len(raw) == stamp[-1] and identity(os.fstat(stream.fileno())) == stamp,
                            "installation-file-drift")
                    content[path] = hashlib.sha256(raw).digest()
            require(inventory() == start, "installation-file-drift")
            return start, content
        except OSError:
            raise setup.Refused("installation-file-drift") from None

    def check_install_slot(self, source, registration, before, intent):
        """Only a new installation needs the last, otherwise unoccupied slot."""
        records = window_records(source, self.runner, registration["window"]["id"])
        earlier, prefix, current = records
        require(not predecessor_required() or earlier, "reviewed-install-predecessor")
        fresh = self.for_window(source, records)
        require(prefix == self.prefix and fresh.previous == self.previous and
                fresh.expected_history == self.expected_history, "successor-custody-drift")
        same(current, registration, "owner-window-drift")
        self.require_no_rejection()
        require(not self.path("cleanup").exists(), "installation-already-closed")
        baseline = self.saved("baseline")
        same(baseline, {**self.key, "original": before}, "registered-baseline-drift")
        require(common.sha256_value(baseline) == registration["baseline_sha256"], "registered-baseline-drift")
        expected = {stem + name for stem, _, names in earlier for name in names}
        expected.update({prefix + "baseline.json", prefix + "owner.json"})
        if intent is not None:
            same(self.saved("install-intent"), intent, "install-intent-drift")
            expected.add(prefix + "install-intent.json")
        # The historical reader deliberately returns at a matching owner. A writer
        # must also notice files from an unexpected later reservation.
        root = custody_prefix()
        actual = {path.name for path in self.directory.iterdir() if path.name.casefold().startswith(root)}
        require(actual == expected, "unexpected-installation-evidence")

    def path(self, name):
        return self.directory / (self.prefix + name + ".json")

    def require_no_rejection(self):
        # A matching deployment cannot be attributed to a refused request.
        # Even an incomplete record needs owner review. Only absence is safe.
        for phase in ("install", "remove"):
            try:
                self.path(phase + "-http").lstat()
            except FileNotFoundError:
                continue
            raise setup.Refused("provider-rejection-on-record")

    def publish(self, name, value):
        if name in {"install-intent", "remove-intent", "install-unsent", "install-ack", "remove-ack",
                    "install-readback", "remove-readback", "cleanup"}:
            self.require_no_rejection()
        path = setup.private_path(self.path(name), self.runner.root)
        stage_fixture.publish_private(path, value)
        setup.check_private_state(path, self.runner)

    def saved(self, name):
        if name == "result":
            value = self.peek_result()
            require(value is not None, "result-slot-open")
            return value
        return reset.read_private(self.path(name), self.runner)

    @contextmanager
    def result_db(self):
        path = setup.private_path(self.path("result").with_suffix(".sqlite"), self.runner.root)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        setup.check_private_state(path, self.runner)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS result(slot INTEGER PRIMARY KEY CHECK(slot=1), payload BLOB NOT NULL)")
            yield db

    def result_exists(self):
        return self.peek_result() is not None

    def peek_result(self):
        path = setup.private_path(self.path("result").with_suffix(".sqlite"), self.runner.root)
        if not path.exists():
            return None
        setup.check_private_state(path, self.runner)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            schema = db.execute("SELECT type FROM sqlite_master WHERE name='result'").fetchall()
            if not schema:
                require(not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall(), "result-slot-invalid")
                return None  # A concurrent first writer may still be initializing its empty journal.
            require(schema == [("table",)], "result-slot-invalid")
            rows = db.execute("SELECT payload FROM result WHERE slot=1").fetchall()
        if not rows:
            return None
        require(len(rows) == 1 and type(rows[0][0]) is bytes and len(rows[0][0]) <= 8192, "result-slot-invalid")
        return common.loads_strict(rows[0][0])

    def store_result(self, candidate, fallback, deadline):
        self.require_no_rejection()
        with self.result_db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO result(slot,payload)
                SELECT 1, CASE WHEN CAST(strftime('%s','now') AS INTEGER) < ? THEN ? ELSE ? END
                ON CONFLICT(slot) DO NOTHING""", (deadline, encoded(candidate), encoded(fallback)))
        return self.require_result_closed()

    def prepare(self, client):
        # Unscoped first-window inspect must never recreate a missing reviewed baseline.
        require(not predecessor_required() or self.previous is not None, "reviewed-prepare-predecessor")
        before = self.surface.read(client)
        self.surface.original(before)
        baseline = {**self.key, "original": before}
        if self.previous:
            require(common.sha256_value(baseline) == self.previous["baseline_sha256"], "successor-baseline-drift")
        try:
            self.publish("baseline", baseline)
        except FileExistsError:
            same(self.saved("baseline"), baseline, "existing-baseline-changed")

    def baseline(self):
        receipt = self.saved("baseline")
        before = receipt["original"]
        same(receipt, {**self.key, "original": before}, "installation-custody-drift")
        self.surface.original(before)
        return before

    def change(self, phase, client, reservation):
        """Borrow the owner's registered window for this one exact transition."""
        require(phase in ("install", "remove") and client.app_id == self.surface.target["app_id"] and
                client.postgres_cluster_id == self.surface.target["postgres_id"] and client.allow_put is True and
                not client.mutation_attempted, "staging-writer-capability")
        require(not self.path("cleanup").exists(), "installation-already-closed")
        before = self.baseline()
        # The authority must fence every writer through the final read, send, and response.
        # A local file, caller boolean or operator-supplied deployment ID is insufficient.
        with reservation.hold(self.key, phase) as window:
            # Check the borrowed guard against protected custody and the installed controller's clock.
            require(set(window) == {"id", "opens", "stop_collection", "custody"} and setup.canonical_uuid(window["id"]) and
                    type(window["custody"]) is str and Path(window["custody"]).is_absolute() and
                    Path(window["custody"]).samefile(self.directory) and
                    all(type(window[k]) is int for k in ("opens", "stop_collection")) and
                    0 < window["opens"] < window["stop_collection"] and window["opens"] <= time.time(), "invalid-window")
            candidate = installed(before["spec"], window["id"])
            if phase == "install":
                live = self.surface.read(client)
                same(live, before, "staging-baseline-changed")
                require(time.time() < window["stop_collection"], "installation-expired")
                desired = candidate
            else:
                same(window, self.saved("install-intent")["window"], "reservation-changed")
                self.require_result_closed()
                live, _ = self.read_installation(client, before, candidate)
                desired = before["spec"]
            history = client.history()
            if phase == "install" and self.previous:
                require(common.sha256_value(history) == self.expected_history, "successor-history-drift")
            if phase == "install":
                reservation.recheck_install(window, before)
            require(live["deployment"] in history, "prior-deployment-absent")
            deadline = window["stop_collection"] if phase == "install" else None
            issued = int(time.time())
            require(deadline is None or issued < deadline, "installation-expired")
            intent = {**self.key, "from": live["deployment"], "target_sha256": common.sha256_value(desired),
                      "window": window, "history": history, "issued": issued}
            self.publish(phase + "-intent", intent)
            # Both a timeout and a partial reply consume this one durable capability.
            try:
                if phase == "install":
                    def record_expiry():
                        self.publish("install-unsent", {"intent_sha256": common.sha256_value(intent)})
                    response = client.send_once(desired, deadline, record_expiry=record_expiry,
                                                check_install=lambda: reservation.recheck_install(window, before, intent))
                else:
                    response = client.send_once(desired, None)
            except common.ReleaseError as exc:
                # Evidence for provider support only. A definitive rejection is not
                # proof the transport was never called. Keep the original intent.
                cause = exc.__cause__
                if (type(exc) is common.ReleaseError and exc.reason == "provider-rejected" and
                        isinstance(cause, urllib.error.HTTPError) and cause.code in do_app.DEFINITIVE_REJECTIONS):
                    try:
                        record = {"intent_sha256": common.sha256_value(intent), "status": int(cause.code)}
                        request_id = cause.headers.get("x-request-id") if cause.headers else None
                        if type(request_id) is str and setup.canonical_uuid(request_id):
                            record["request_id"] = request_id
                        self.publish(phase + "-http", record)
                    except Exception:
                        # A failed write cannot permit a retry or mask the provider error.
                        pass
                raise
            app = do_app.app_object(response)
            require(app.get("id") == self.surface.target["app_id"], "staging-response-app")
            same_spec(app.get("spec"), desired, "staging-response-spec")
            ids = {row["id"] for key in ("pending_deployment", "in_progress_deployment", "active_deployment")
                   if type(row := app.get(key)) is dict and setup.canonical_uuid(row.get("id")) and row["id"] != live["deployment"]}
            require(len(ids) == 1 and ids.isdisjoint(history), "staging-response-deployment-ambiguous")
            self.publish(phase + "-ack", {**self.key, "from": live["deployment"], "to": ids.pop(),
                                          "target_sha256": common.sha256_value(desired)})

    def reconcile(self, phase, client, reservation):
        """GET-only recovery of an interrupted submission under its original continuous reservation."""
        require(phase in ("install", "remove") and client.allow_put is False and
                client.app_id == self.surface.target["app_id"] and client.postgres_cluster_id == self.surface.target["postgres_id"],
                "read-only-reconciliation-required")
        before = self.baseline()
        desired = installed(before["spec"], self.saved("install-intent")["window"]["id"]) if phase == "install" else before["spec"]
        intent = self.checked_intent(phase, desired)
        origin = intent["from"]
        if phase == "install":
            require(origin == before["deployment"], "intent-origin")
            require(not self.path("install-unsent").exists(), "installation-refused-before-send")
        else:
            require(origin in {before["deployment"], self.saved("install-ack")["to"]}, "intent-origin")
            self.require_result_closed()
        try:
            with reservation.hold(self.key, phase) as window:
                same(self.saved("install-intent")["window"], window, "reservation-changed")
                history = client.history()
                found = set(history) - set(intent["history"])
                require(len(found) == 1 and set(history) == set(intent["history"]) | found, "no-unique-new-deployment")
                self.require_no_rejection()
                identity = found.pop()
                entry = do_app.deployment_object(client.get_deployment(identity))
                require(entry.get("id") == identity and entry.get("previous_deployment_id") == origin and
                        not entry.get("cloned_from") and str(entry.get("cause", "")).lower() == "app spec updated",
                        "provider-deployment-lineage")
                stamp = entry["created_at"]
                require(type(stamp) is str and stamp.endswith("Z") and
                        intent["issued"] <= dt.datetime.fromisoformat(stamp).timestamp() <= time.time(), "deployment-chronology")
                same_spec(entry.get("spec"), desired, "recovered-spec-drift")
                witness = {"original": before, "candidate": desired, "to": identity, "allow_return": True} if phase == "install" else None
                live = self.surface.read(client, installation=witness)
                require(live["deployment"] == identity or (phase == "install" and live["deployment"] == origin and
                        entry.get("phase") in {"ERROR", "CANCELED"}), "recovered-deployment-not-settled")
                returned = (phase == "install" and live["deployment"] == origin and
                            entry.get("phase") in {"ERROR", "CANCELED"} and encoded(live["spec"]) == encoded(before["spec"]))
                if not returned:
                    same_spec(live["spec"], desired, "recovered-live-spec-drift")
                same(client.history(), history, "recovery-history-changed")
                ack = {**self.key, "from": origin, "to": identity, "target_sha256": intent["target_sha256"]}
                provenance = {"evidence": "provider-deployment-history", "ack": ack, "original_already_returned": returned,
                              "prior_history_sha256": common.sha256_value(intent["history"]), "history_sha256": common.sha256_value(history)}
                for name, record in ((phase + "-readback", provenance), (phase + "-ack", ack)):
                    try:
                        self.publish(name, record)
                    except FileExistsError:
                        same(self.saved(name), record, "existing-recovery-drift")
                return ack
        except Exception:
            try:
                self.publish(phase + "-incident", {**self.key, "phase": phase, "status": "cleanup-pending-owner-reconciliation"})
            except FileExistsError:
                pass
            raise

    def checked_intent(self, phase, desired):
        record = self.saved(phase + "-intent")
        require(set(record) == set(self.key) | {"from", "target_sha256", "window", "history", "issued"} and
                type(record["history"]) is list and record["history"] == sorted(set(record["history"])) and
                all(setup.canonical_uuid(item) for item in record["history"]) and record["from"] in record["history"] and
                type(record["issued"]) is int and record["window"]["opens"] <= record["issued"] and
                (phase != "install" or record["issued"] < record["window"]["stop_collection"]), "intent-history-drift")
        if phase == "install" and self.expected_history is not None:
            require(common.sha256_value(record["history"]) == self.expected_history, "successor-history-drift")
        same({k: record.get(k) for k in self.key}, self.key, "intent-subject-drift")
        require(record["target_sha256"] == common.sha256_value(desired), "intent-spec-drift")
        return record

    def no_submission_history(self, before, window):
        """Return the pre-send history only when the transport recorded its own refusal."""
        self.require_no_rejection()
        require(not any(self.path(name).exists() for name in ("install-ack", "install-readback", "remove-intent", "remove-ack"))
                and not self.result_exists(), "install-may-have-been-submitted")
        if not self.path("install-intent").exists():
            require(not self.path("install-unsent").exists(), "unsent-without-intent")
            return None
        require(self.path("install-unsent").exists(), "install-may-have-been-submitted")
        intent = self.checked_intent("install", installed(before["spec"], window["id"]))
        same(intent["window"], window, "reservation-changed")
        require(intent["from"] == before["deployment"], "intent-origin")
        same(self.saved("install-unsent"), {"intent_sha256": common.sha256_value(intent)}, "unsent-intent-drift")
        return intent["history"]

    def check_active_ack(self, phase, live, desired, prior):
        require(live["deployment"] != prior, "deployment-not-replaced")
        require(self.checked_intent(phase, desired)["from"] == prior, "staging-intent-drift")
        same(self.saved(phase + "-ack"), {**self.key, "from": prior, "to": live["deployment"],
                                          "target_sha256": common.sha256_value(desired)}, "staging-ack-drift")
        same_spec(live["spec"], desired, "staging-accepted-private-spec-drift")

    def read_installation(self, client, before, candidate):
        receipt = self.saved("install-ack")
        to = receipt["to"]
        require(setup.canonical_uuid(to) and to != before["deployment"], "installation-id-invalid")
        live = self.surface.read(client, installation={"original": before, "candidate": candidate, "to": to})
        failed = live["deployment"] == before["deployment"]
        self.check_active_ack("install", {**live, "deployment": to} if failed else live, candidate, before["deployment"])
        return live, failed

    def collection_state(self, client, before, candidate, identity):
        evidence = {"original": before, "candidate": candidate, "to": identity, "allow_return": True}
        live = self.surface.read(client, installation=evidence)
        returned = live["deployment"] == before["deployment"] and encoded(live["spec"]) == encoded(before["spec"])
        if returned:
            prior = self.saved("install-intent")["history"]
            same(client.history(), sorted(prior + [identity]), "provider-return-history-drift")
            self.runner.health(self.surface.target["origin"])
            same(self.surface.read(client, installation=evidence), live, "provider-return-health-drift")
            same(client.history(), sorted(prior + [identity]), "provider-return-history-drift")
        # Surface.read authenticates the exact failed attempted deployment independently
        # when the provider still serves the old active deployment.
        attested = {"deployment": identity, "spec": candidate} if live["deployment"] == before["deployment"] else live
        self.check_active_ack("install", attested, candidate, before["deployment"])
        return returned

    def archived_job(self, client, identity, desired):
        dep = do_app.deployment_object(client.get_deployment(identity))
        require(dep.get("id") == identity, "archive-deployment-mismatch")
        same_spec(dep.get("spec"), desired, "archive-installed-spec-mismatch")
        jobs = dep["jobs"]
        require(type(jobs) is list and len(jobs) == 2 and all(type(row) is dict for row in jobs) and
                {row.get("name") for row in jobs} == {common.PRE_DEPLOY_JOB, NAME}, "archive-runtime-inventory")
        component = next(row for row in jobs if row["name"] == NAME)
        require(component.get("source_image_digest", WEB) == WEB, "archive-runtime-component")
        return {"created_at": dep["created_at"], "observed_image": component.get("source_image_digest")}

    def result(self, client, *, close=False):
        """Collect one successful signed child from this installed job's historical component logs."""
        require(client.allow_put is False and client.app_id == self.surface.target["app_id"] and
                client.postgres_cluster_id == self.surface.target["postgres_id"], "staging-archive-scope")
        before = self.baseline()
        if self.result_exists():
            return self.require_result_closed()
        intent = self.saved("install-intent")
        window = intent["window"]
        desired = installed(before["spec"], window["id"])
        identity = self.saved("install-ack")["to"]
        was_returned = self.collection_state(client, before, desired, identity)
        fallback = {**self.key, "install": identity, "result": "indeterminate",
                    "reason": "successful-child-frame-unavailable", "next": "remove"}
        if time.time() >= window["stop_collection"]:
            return self.store_result(fallback, fallback, window["stop_collection"])
        result = None
        try:
            binding = self.archived_job(client, identity, desired)
            found = seed_job_archive.reports(client, identity, window, intent["issued"], binding["created_at"],
                                             seed_job_output.vocabulary(self.runner))
            if found:
                same(self.archived_job(client, identity, desired), binding, "archive-component-drift")
                selected = found[0]
                result = {**self.key, "install": identity, "result": "verified", "next": "remove",
                          "evidence": "successful-database-child-exit", "frame_process_sha256": common.sha256_text(selected.process),
                          "payload_sha256": selected.payload_sha256, "counts": selected.aggregate}
        except (setup.Refused, common.ReleaseError, OSError, ValueError, KeyError, TypeError, http.client.HTTPException, zlib.error):
            # Never print or persist remote bodies, bearer data, signed URLs or raw permission rows.
            # An opaque archive cannot prevent an explicit count-free close followed by removal.
            result = None
        now_returned = self.collection_state(client, before, desired, identity)
        require(not was_returned or now_returned, "provider-return-reversed")
        if result is None and not close and time.time() < window["stop_collection"]:
            return self.require_result_closed() if self.result_exists() else None
        return self.store_result(result or fallback, fallback, window["stop_collection"])

    def require_result_closed(self):
        before = self.baseline()
        desired = installed(before["spec"], self.saved("install-intent")["window"]["id"])
        intent = self.checked_intent("install", desired)
        ack = self.saved("install-ack")
        require(intent["from"] == before["deployment"] and setup.canonical_uuid(ack.get("to")) and
                ack["to"] not in intent["history"], "result-installation-drift")
        same(ack, {**self.key, "from": before["deployment"], "to": ack["to"],
                   "target_sha256": intent["target_sha256"]}, "result-installation-drift")
        receipt = self.saved("result")
        required = {**self.key, "install": ack["to"], "next": "remove"}
        same({key: receipt.get(key) for key in required}, required, "result-slot-drift")
        if receipt.get("result") == "indeterminate":
            same(receipt, {**required, "result": "indeterminate", "reason": "successful-child-frame-unavailable"},
                 "result-slot-drift")
        else:
            require(receipt.get("result") == "verified" and set(receipt) == set(required) | {"frame_process_sha256", "payload_sha256", "counts", "result", "evidence"} and
                    receipt["evidence"] == "successful-database-child-exit" and all(type(receipt[k]) is str and
                    re.fullmatch("[0-9a-f]{64}", receipt[k]) for k in ("frame_process_sha256", "payload_sha256")) and
                    type(receipt["counts"]) is dict, "result-slot-drift")
            seed_job_output.verify_saved_counts(receipt["counts"])
        return receipt

    def confirm_cleanup(self, client):
        self.require_result_closed()
        original = self.baseline()
        live = self.surface.read(client)
        prior = self.saved("remove-intent")["from"]
        require(prior in {original["deployment"], self.saved("install-ack")["to"]}, "removal-source-drift")
        self.check_active_ack("remove", live, original["spec"], prior)
        self.runner.health(self.surface.target["origin"])
        same(self.surface.read(client), live, "staging-cleanup-health-drift")
        receipt = {**self.key, "result": "original-spec-and-health-verified",
                   "deployment_sha256": common.sha256_text(live["deployment"])}
        try:
            self.publish("cleanup", receipt)
        except FileExistsError:
            same(self.saved("cleanup"), receipt, "cleanup-receipt-drift")
        return receipt

    def confirm_provider_return(self, client, reservation):
        """Recognize an already restored desired/ACTIVE original without issuing an inverse update."""
        require(client.allow_put is False, "read-only-reconciliation-required")
        before = self.baseline()
        candidate = installed(before["spec"], self.saved("install-intent")["window"]["id"])
        ack = self.saved("install-ack")
        with reservation.hold(self.key, "remove") as window:
            same(window, self.saved("install-intent")["window"], "reservation-changed")
            require(not self.path("remove-intent").exists(), "removal-already-attempted")
            self.check_active_ack("install", {"deployment": ack["to"], "spec": candidate}, candidate, before["deployment"])
            def observe_return():
                live = self.surface.read(client)
                same(live["spec"], before["spec"], "provider-return-spec-drift")
                require(live["deployment"] == before["deployment"], "provider-return-deployment-drift")
                failed = do_app.deployment_object(client.get_deployment(ack["to"]))
                require(failed.get("id") == ack["to"] and failed.get("phase") in {"ERROR", "CANCELED"},
                        "provider-return-not-terminal")
                same_spec(failed.get("spec"), candidate, "failed-install-drift")
                same(client.history(), sorted(self.saved("install-intent")["history"] + [ack["to"]]), "provider-return-history-drift")
                return live
            first = observe_return()
            self.runner.health(self.surface.target["origin"])
            same(observe_return(), first, "provider-return-health-drift")
            self.result(client, close=True)
            receipt = {**self.key, "result": "provider-return-original-and-health-verified", "deployment_sha256": self.surface.original_deployment}
            try:
                self.publish("cleanup", receipt)
            except FileExistsError:
                same(self.saved("cleanup"), receipt, "cleanup-receipt-drift")
            return receipt


def owner_report(runner, private_file, window_id):
    """Return only validated counts and historical cleanup status, using private local custody."""
    require(private_file is not None and setup.canonical_uuid(window_id), "report-owner-scope")
    source = setup.private_path(private_file, runner.root)
    raw = reset.read_private(source, runner)
    records = window_records(source, runner, window_id)
    _, prefix, registration = records
    require(registration is not None, "report-registration-drift")
    require(not runner.git("status", "--porcelain", "--untracked-files=all") and
            registration["operator_sha"] == runner.git("rev-parse", "HEAD") and
            registration["window"]["id"] == window_id and registration["source"] == str(source) and
            Path(registration["window"]["custody"]).samefile(source.parent), "report-registration-drift")
    canonical = dict(raw)
    marked = canonical.get("pending_operation") == "seed:" + window_id
    if marked:
        if registration["pending_present"]:
            canonical["pending_operation"] = registration["prior_pending"]
        else:
            del canonical["pending_operation"]
    require(common.sha256_value(canonical) == registration["state_sha256"], "report-owner-state-drift")
    pins = setup.object_json((runner.root / "release/deployment/ship-target-staging.json").read_bytes())
    production = setup.object_json((runner.root / "release/deployment/ship-target.json").read_bytes())
    template = setup.object_json(contract.TEMPLATE_PATH.read_bytes())
    target = stage_fixture.export_target(canonical, pins, production, template)
    recorded = reset.read_private(source.parent / (prefix + "baseline.json"), runner)
    require(common.sha256_value(recorded) == registration["baseline_sha256"], "report-baseline-drift")
    images = contract.image_set(recorded["original"]["spec"])
    op = Installation(source.parent, Surface(target, template, pins, production, images, recorded["prior_deployment_sha256"]), runner)
    op = op.for_window(source, records)
    before = op.baseline()
    has_intent = op.path("install-intent").exists()
    unsent = op.path("install-unsent").exists()
    if unsent:
        op.no_submission_history(before, registration["window"])
    submitted = has_intent and not unsent
    closed = op.path("cleanup").exists()
    require(marked or closed or not has_intent, "report-owner-marker-drift")
    result = {"result": "pending" if submitted else "not-started", "cleanup": "pending" if submitted else "no-update-issued"}
    desired = installed(before["spec"], window_id)
    if submitted:
        intent = op.checked_intent("install", desired)
        same(intent["window"], registration["window"], "report-window-drift")
        require(intent["from"] == before["deployment"], "report-original-drift")
    if op.result_exists():
        require(submitted, "report-result-without-intent")
        receipt = op.require_result_closed()
        result["result"] = receipt["result"]
        if receipt["result"] == "verified":
            result["permissions"] = receipt["counts"]["permissions"]
            result["reseller"] = receipt["counts"]["reseller"]
    if closed:
        cleanup = op.saved("cleanup")
        outcome = cleanup["result"]
        identity = op.surface.original_deployment
        if outcome == "original-spec-and-health-verified":
            require(submitted and result["result"] in {"verified", "indeterminate"}, "report-missing-result")
            remove = op.checked_intent("remove", before["spec"])
            ack = op.saved("remove-ack")
            require(remove["from"] in {before["deployment"], op.saved("install-ack")["to"]} and
                    setup.canonical_uuid(ack["to"]) and ack["to"] not in remove["history"], "report-remove-drift")
            same(remove["window"], registration["window"], "report-window-drift")
            op.check_active_ack("remove", {"deployment": ack["to"], "spec": before["spec"]}, before["spec"], remove["from"])
            identity = common.sha256_text(ack["to"])
        elif outcome == "provider-return-original-and-health-verified":
            require(submitted and result["result"] in {"verified", "indeterminate"} and not op.path("remove-intent").exists(),
                    "report-provider-return-drift")
        else:
            require(outcome == "no-submission-original-and-health-verified" and not submitted and not op.result_exists(),
                    "report-unknown-cleanup")
        same(cleanup, {**op.key, "result": outcome, "deployment_sha256": identity}, "report-cleanup-drift")
        result["cleanup"] = outcome
    # A rejected PUT is evidence for the owner, never a pre-send refusal or cleanup.
    for phase in ("install", "remove"):
        if not op.path(phase + "-http").exists():
            continue
        require(submitted and marked and not closed and "provider_rejection" not in result and
                not any(op.path(phase + suffix).exists() for suffix in ("-ack", "-readback")),
                "report-rejection-conflict")
        if phase == "install":
            require(result["result"] == "pending" and not op.path("remove-intent").exists(),
                    "report-rejection-conflict")
            target_intent = intent
        else:
            require(result["result"] in {"verified", "indeterminate"}, "report-rejection-conflict")
            target_intent = op.checked_intent("remove", before["spec"])
            same(target_intent["window"], registration["window"], "report-window-drift")
            require(target_intent["from"] in {before["deployment"], op.saved("install-ack")["to"]},
                    "report-remove-drift")
        evidence = op.saved(phase + "-http")
        status = evidence.get("status")
        require(type(status) is int and status in do_app.DEFINITIVE_REJECTIONS, "report-http-status")
        expected = {"intent_sha256": common.sha256_value(target_intent), "status": status}
        if "request_id" in evidence:
            require(setup.canonical_uuid(evidence["request_id"]), "report-request-id")
            expected["request_id"] = evidence["request_id"]
        same(evidence, expected, "report-rejection-drift")
        result["provider_rejection"] = {"phase": phase, "status": status}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("report", "inspect", "reserve", "cancel-before-install", "install", "observe", "close-observation", "remove",
                        "recover-install", "recover-remove", "finish", "finish-provider-return"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--stage-receipts", type=Path, help="retained ordinary staging receipts from the reviewed release")
    parser.add_argument("--target", type=Path, help="owner's existing staging target export")
    parser.add_argument("--private-file", type=Path, help="canonical owner state used by ordinary staging setup")
    parser.add_argument("--window-id", help="same maintenance UUID for every phase")
    parser.add_argument("--stop-collection", type=int, help="UTC epoch second at which the result window closes")
    parser.add_argument("--confirm-maintenance-window", action="store_true",
                        help="owner established and continues to maintain the coordinated exclusive staging window")
    args = parser.parse_args(argv)
    client = None
    try:
        if args.command == "report":
            require(args.config is None and args.target is None and args.stage_receipts is None and args.stop_collection is None and
                    not args.confirm_maintenance_window, "report-local-only")
            print(json.dumps(owner_report(setup.Runner(), args.private_file, args.window_id), sort_keys=True))
            return 0
        require(args.config is not None and args.target is not None, "staging-operator-config-required")
        reset.safe_environment(os.environ)
        contract.validate_environment(os.environ)
        require(os.environ.get("GH_HOST", "github.com") == "github.com" and
                not {"GH_TOKEN", "GITHUB_TOKEN", "GH_REPO"}.intersection(os.environ), "staging-ambient")
        runner = reset.Runner()
        operator = args.command != "inspect"
        if operator:
            require(args.confirm_maintenance_window and setup.canonical_uuid(args.window_id) and args.private_file is not None,
                    "owner-window-confirmation")
            require((args.stop_collection is not None) == (args.command == "reserve"), "reserve-deadline-only")
        target = reset.read_private(args.target, runner)
        target_path = args.target.absolute()
        config = setup.private_path(args.config, runner.root)
        setup.check_private_state(config, runner)
        require(config != target_path, "staging-input-path")
        if operator:
            private = setup.private_path(args.private_file, runner.root)
            require(private not in {config, target_path}, "aliased-private-input")
            require(private.parent == target_path.parent, "owner-state-custody")
        pins = setup.object_json((runner.root / "release/deployment/ship-target-staging.json").read_bytes())
        production = setup.object_json((runner.root / "release/deployment/ship-target.json").read_bytes())
        template = setup.object_json(contract.TEMPLATE_PATH.read_bytes())
        contract.validate_target(target, pins, production, template)
        original_deployment = prior_deployment(target, target_path.parent, runner, args.stage_receipts)
        images = verify_subject(runner, target, existing_installation=args.command not in {"inspect", "reserve", "install"})
        surface = Surface(target, template, pins, production, images, original_deployment)
        runner.release_idle()
        if args.command in {"reserve", "install"}:
            runner.ci(runner.git("rev-parse", "HEAD"))
        require(config.is_file() and config.stat().st_size < 65536, "staging-config-shape")
        client = SeedClient(target, setup.parse_doctl_config(config.read_text(encoding="utf-8")),
                            expected_app_id_sha256=pins["app_id_sha256"], allow_put=args.command in {"install", "remove"})
        installation = Installation(target_path.parent, surface, runner)
        if not operator:
            installation.prepare(client)
        else:
            owner = seed_job_owner.OwnerWindow(installation, args.private_file, args.window_id, args.confirm_maintenance_window)
            record = owner.execute(args.command, client, args.stop_collection)
            if args.command in {"observe", "close-observation"}:
                print("staging seed collection " + (record["result"] if record is not None else "pending"))
                return 0
        print("staging seed phase recorded")
        return 0
    except Exception as exc:
        cause = exc.__cause__
        if (args.command in {"install", "remove"} and client is not None and client.mutation_attempted and
                type(exc) is common.ReleaseError and exc.reason == "provider-rejected" and
                isinstance(cause, urllib.error.HTTPError) and type(cause.code) is int and
                cause.code in do_app.DEFINITIVE_REJECTIONS):
            print(f"staging seed {args.command} rejected (HTTP {cause.code}). Keep the reservation. "
                  "Do not retry the update.", file=sys.stderr)
        else:
            print("staging seed phase refused; retain existing custody for reconciliation", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.scrub()


if __name__ == "__main__":
    sys.exit(main())
