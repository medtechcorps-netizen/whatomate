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
import sys
import tempfile
import time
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
    bootstrap = release_record.load_bootstrap()
    with tempfile.TemporaryDirectory(prefix="seed-records-") as folder:
        chain = release_record.resolve_chain(gh, runner.root, bootstrap=bootstrap, work_dir=Path(folder))
        if existing_installation:
            matches = [e for e in chain.entries if e.release == RELEASE]
            require(len(matches) == 1, "original-signed-release-missing")
            entry = matches[0]
        else:
            entry = chain.latest
        require((entry.release, entry.sha, entry.manifest_sha256, entry.images["web"]) ==
                (RELEASE, SOURCE, MANIFEST, WEB), "signed-release-changed")
        release_record.verify_images(gh, entry.images, SOURCE, bootstrap)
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
    def send_once(self, spec, deadline, *, record_expiry=None):
        if deadline is None:
            return self.put_app_once(spec)
        original = self._opener

        class Deadline:
            def open(self, request, timeout):
                require(request.get_method() == "PUT", "staging-writer-capability")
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
        return f"{self.app_path}/deployments?page={page}&per_page=10"

    def component_archives(self, identity):
        require(setup.canonical_uuid(identity) and not self.allow_put, "staging-archive-scope")
        return self._get(self.deployment_path(identity) + "/components/" + NAME + "/logs?type=DEPLOY&follow=false", "staging-job-archive")

    def _url(self, path):
        if re.fullmatch(re.escape(self.app_path) + r"/deployments/([a-f0-9-]{36})/components/" + NAME + r"/logs\?type=DEPLOY&follow=false", path):
            require(setup.canonical_uuid(path.split("/")[5]), "staging-archive-deployment")
            return common.API_ORIGIN + path
        if path in {self.history_path(page) for page in range(1, 101)}:
            return common.API_ORIGIN + path
        return super()._url(path)

    def history(self):
        ids = set()
        total = None
        for page in range(1, 101):
            current = self._get(self.history_path(page), "staging-deployment-history")
            rows, count = current["deployments"], current["meta"]["total"]
            require(type(rows) is list and len(rows) <= 10 and type(count) is int and 0 < count <= 1000 and
                    (total is None or count == total), "deployment-history-incomplete")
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
                    len(rows) == 10 and len(ids) < total, "deployment-history-pagination")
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
        self.key = {"app_sha256": surface.pins["app_id_sha256"], "prior_deployment_sha256": surface.original_deployment,
                    "source": SOURCE, "manifest_sha256": MANIFEST}

    def path(self, name):
        return self.directory / (self.prefix + name + ".json")

    def publish(self, name, value):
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
        with self.result_db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO result(slot,payload)
                SELECT 1, CASE WHEN CAST(strftime('%s','now') AS INTEGER) < ? THEN ? ELSE ? END
                ON CONFLICT(slot) DO NOTHING""", (deadline, encoded(candidate), encoded(fallback)))
        return self.require_result_closed()

    def prepare(self, client):
        before = self.surface.read(client)
        self.surface.original(before)
        baseline = {**self.key, "original": before}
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
            require(live["deployment"] in history, "prior-deployment-absent")
            deadline = window["stop_collection"] if phase == "install" else None
            issued = int(time.time())
            require(deadline is None or issued < deadline, "installation-expired")
            intent = {**self.key, "from": live["deployment"], "target_sha256": common.sha256_value(desired),
                      "window": window, "history": history, "issued": issued}
            self.publish(phase + "-intent", intent)
            # Both a timeout and a partial reply consume this one durable capability.
            if phase == "install":
                def record_expiry():
                    self.publish("install-unsent", {"intent_sha256": common.sha256_value(intent)})
                response = client.send_once(desired, deadline, record_expiry=record_expiry)
            else:
                response = client.send_once(desired, None)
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
        same({k: record.get(k) for k in self.key}, self.key, "intent-subject-drift")
        require(record["target_sha256"] == common.sha256_value(desired), "intent-spec-drift")
        return record

    def no_submission_history(self, before, window):
        """Return the pre-send history only when the transport recorded its own refusal."""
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
    prefix = custody_prefix()
    registration = reset.read_private(source.parent / (prefix + "owner.json"), runner)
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
    except Exception:
        print("staging seed phase refused; retain existing custody for reconciliation", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.scrub()


if __name__ == "__main__":
    sys.exit(main())
