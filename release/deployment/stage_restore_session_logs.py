"""Acquire archived staging restore session observations from the protected staging job."""
import argparse
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import do_app
import ship
import ship_common as common
import stage_adapters
import stage_restore as preflight
import stage_restore_overlay as overlay
import stage_restore_receipt as history
from stage_restore import contract, require
from stage_restore_contract import provider_instant

ARCHIVE_HOST = "appbuild-logs-sgp1.sgp1.digitaloceanspaces.com"
LIMIT = 8 * 1024 * 1024
WEB = "omnitech-web"
JOB = common.PRE_DEPLOY_JOB
KINDS = {WEB: "RUN", JOB: "DEPLOY"}
ROLES = {"staging-runtime": "rereply_app", "staging-owner": "doadmin"}
SLOTS = {WEB: {"WHATOMATE_DATABASE__URL": "rereply_app"},
         JOB: {"WHATOMATE_DATABASE__URL": "rereply_app", "WHATOMATE_DATABASE__MIGRATION_URL": "doadmin"}}
BIND = "input-invalid:restore-session-binding"
DEPLOY = "cas-changed:restore-session-deployment"
ARCHIVE = "provider-invalid:restore-session-archive"
REPORT = "provider-invalid:restore-session-report"
FRAME = b"REREPLY_STAGING_RESTORE_SESSION_V1 "


class LogClient(preflight.ReadClient):
    accepted_deployment = None

    def manifest_path(self, component):
        return self.deployment_path(self.accepted_deployment) + "/components/" + component + "/logs?type=" + KINDS[component] + "&follow=false"

    def _url(self, path):
        if self.accepted_deployment and path in (self.manifest_path(WEB), self.manifest_path(JOB)):
            return common.API_ORIGIN + path
        return super()._url(path)

    def manifest(self, component):
        return self._get(self.manifest_path(component), "restore-component-logs")


def restored_state(client, target, template, binding):
    app = do_app.app_object(client.get_app())
    require(app.get("id") == target["app_id"] and app.get("default_ingress") == target["origin"]
            and not app.get("pinned_deployment"), DEPLOY)
    do_app.no_transition(app)
    identity = do_app.active_id(app)
    require(common.sha256_text(identity) == binding["restored_deployment_sha256"], DEPLOY)
    dep = do_app.deployment_object(client.get_deployment(identity))
    require(dep.get("id") == identity and dep.get("phase") == "ACTIVE", DEPLOY)
    spec = app.get("spec")
    images = contract.image_set(spec)
    contract.validate_spec(spec, target, template, images)
    for observed in (spec, dep.get("spec"), app["active_deployment"].get("spec", spec)):
        require(contract.spec_fingerprint(observed) == binding["restored_spec_sha256"], DEPLOY)
    require(do_app.migration_succeeded(dep, job_name=JOB, web_digest=images["web"]), DEPLOY)
    for key, name in (("services", WEB), ("jobs", JOB)):
        rows = dep.get(key)
        require(isinstance(rows, list), DEPLOY)
        matches = [row for row in rows if isinstance(row, dict) and row.get("name") == name]
        require(len(matches) == 1 and matches[0].get("source_image_digest", images["web"]) == images["web"], DEPLOY)
        reported_source = matches[0].get("source_commit_hash")
        require(reported_source in (None, "", binding["fingerprints"]["source_sha"]), DEPLOY)
    created, activated = instant(dep.get("created_at")), instant(dep.get("phase_last_updated_at"))
    require(created <= activated, DEPLOY)
    return identity, created, activated, images


def instant(value):
    try:
        return provider_instant(value)
    except (ValueError, OverflowError):
        common.fail("provider-invalid:restore-session-time")


def archive_path(url):
    require(isinstance(url, str) and len(url) < 16384 and re.fullmatch(r"[!-~]+", url)
            and "\\" not in url and "#" not in url, ARCHIVE)
    parsed = urlsplit(url)
    require(parsed.scheme == "https" and parsed.netloc in (ARCHIVE_HOST, ARCHIVE_HOST + ":443")
            and parsed.query and re.fullmatch(r"(?:/[a-zA-Z0-9._-]+){4}", parsed.path)
            and not set(parsed.path.split("/")).intersection({".", ".."}), ARCHIVE)
    return parsed.path, parsed.path + "?" + parsed.query


def download(target):
    # Use a separate direct TLS connection; the staging API bearer must never reach Spaces.
    connection = http.client.HTTPSConnection(ARCHIVE_HOST, timeout=20)
    try:
        connection.request("GET", target, headers={"Accept-Encoding": "identity"})
        response = connection.getresponse()
        require(response.status == 200 and not response.headers.get_all("Content-Range"), ARCHIVE)
        lengths = response.headers.get_all("Content-Length", [])
        transfers = response.headers.get_all("Transfer-Encoding", [])
        encodings = response.headers.get_all("Content-Encoding", [])
        require(encodings in ([], ["identity"], ["gzip"]), ARCHIVE)
        require((len(lengths) == 1 and not transfers and re.fullmatch(r"[1-9][0-9]{0,7}", lengths[0])
                 and int(lengths[0]) <= LIMIT) or (not lengths and transfers == ["chunked"]), ARCHIVE)
        wire = response.read(LIMIT + 1)
        require(0 < len(wire) <= LIMIT and (not lengths or len(wire) == int(lengths[0])), ARCHIVE)
        if encodings == ["gzip"]:
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            wire = decoder.decompress(wire, LIMIT + 1)
            require(len(wire) <= LIMIT and decoder.eof and not decoder.unconsumed_tail and not decoder.unused_data, ARCHIVE)
        return wire
    finally:
        connection.close()


def observation(component, manifest, target, created, now, fetch, seen_objects, *, framed=False):
    common.exact_keys(manifest, {"historic_urls"}, ARCHIVE)
    urls = manifest["historic_urls"]
    require(isinstance(urls, list) and 1 <= len(urls) <= 4, ARCHIVE)
    paths = []
    for url in urls:
        obj, path = archive_path(url)
        require(obj not in seen_objects, ARCHIVE)
        seen_objects.add(obj)
        paths.append(path)
    # Field order follows the Go struct. encoding/json sorts its string map keys.
    expected = {"schema_version": 1, "component": component,
                "protected_preflight_sha256": target["protected_preflight_sha256"],
                "restored_private_endpoint_sha256": target["restored_private_endpoint_sha256"],
                "database": "rereply", "postgres_major": 17,
                "verified_current_and_session_users": dict(sorted(SLOTS[component].items()))}
    wire = FRAME + json.dumps(expected, separators=(",", ":")).encode("ascii") + b"\n"
    observed = None
    archives = []
    total = 0
    for path in paths:
        raw = fetch(path)
        total += len(raw)
        require(0 < len(raw) and total <= LIMIT, ARCHIVE)
        archives.append(common.sha256_bytes(raw))
        for line in raw.splitlines(keepends=True):
            if not any(marker in line for marker in (FRAME.rstrip(), b'{"schema_version":1,"component":', b"protected_preflight_sha256",
                                                      b"verified_current_and_session_users", b"staging restore sessions refused")):
                continue
            require(line.endswith(b"\n") and len(line) <= 2048, REPORT)
            stamp, _, payload = line.partition(b" ")
            require(stamp.endswith(b"Z"), REPORT)
            require(observed is None and created <= instant(stamp.decode("ascii")) <= now, REPORT)
            if framed:
                require(payload == wire, REPORT)
            else:
                # Canonical JSON equality distinguishes true from 1, extra fields, different slots and duplicate keys.
                value = common.loads_strict(payload, code=REPORT)
                require(common.sha256_value(value) == common.sha256_value(expected), REPORT)
            observed = stamp.decode("ascii")
    require(observed is not None, REPORT)
    result = {"component": component, "log_type": KINDS[component], "timestamp": observed,
              "report_sha256": common.sha256_value(expected), "archive_content_sha256": archives,
              "reported_current_and_session_users": SLOTS[component]}
    if framed:
        result["framed_record_sha256"] = common.sha256_bytes(wire)
    return result


def observed_archives(source, token, pins, production, expected_template, binding, session_target, expected_sha,
                      attest, opener, fetch, now, *, framed):
    proof = binding["fingerprints"]
    client = LogClient(source, token, pins, proof["restored_postgres_id_sha256"], opener)
    try:
        def read_state():
            restored, cluster_created = preflight.check_inventory(client, source, pins, production, proof)
            state = restored_state(client, restored, expected_template, binding)
            require(instant(cluster_created) <= state[1], DEPLOY)
            return state
        before = read_state()
        client.accepted_deployment, created, activated, images = before
        require(attest(images, expected_sha) == expected_sha, "attestation-unverified:stage-source")
        ceiling = instant((now or (lambda: datetime.now(timezone.utc)))().isoformat())
        require(activated <= ceiling, DEPLOY)
        objects = set()
        reports = [observation(component, client.manifest(component), session_target,
                               created, activated if component == JOB else ceiling, fetch, objects, framed=framed)
                   for component in KINDS]
        require(read_state() == before, DEPLOY)
    finally:
        client.scrub()
    return images, reports


def verify(env, binding, pin, pins, production, template, *, opener=None, fetch=download, attest=None, now=None,
           previous_run=False, github_get=None):
    common.exact_keys(binding, {"schema_version", "fingerprints", "preflight", "restored_deployment_sha256", "restored_spec_sha256"}, BIND)
    require(type(binding["schema_version"]) is int and binding["schema_version"] in (1, 2) and
            common.sha256_value(binding) == common.require_sha256(pin, BIND), BIND)
    proof = binding["fingerprints"]
    require(isinstance(proof, dict) and proof.get("schema_version") == 2, BIND)
    digest = common.sha256_value(proof)
    control, source, token = preflight.admit(env, proof, digest, pins, production, template)
    for key in ("restored_deployment_sha256", "restored_spec_sha256"):
        common.require_sha256(binding[key], BIND)
    require(binding["restored_deployment_sha256"] != proof["deployment_id_sha256"] and
            binding["restored_spec_sha256"] != proof["source_spec_sha256"], BIND)
    if previous_run:
        run_id = common.require_run_id(binding["preflight"]["run_id"], BIND)
        require(run_id != control["run_id"] and binding["schema_version"] == 2, BIND)
        if github_get is None:
            gh = ship.Context(env, ship.Deps(), common.Output(stdout=sys.stderr)).gh()
            def github_get(path):
                return gh._run(["api", "--hostname", "github.com", "--method", "GET", path], code=history.CODE)
        expected = history.collect(github_get, run_id, proof, digest)["receipt"]
    else:
        expected = preflight.receipt(control, proof, digest, ROLES)
    require(common.sha256_value(binding["preflight"]) == common.sha256_value(expected), BIND)
    framed = binding["schema_version"] == 2
    session_target = expected["component_session_target"]
    expected_template = overlay.apply_commands(template, session_target) if framed else template
    if attest is None:
        ctx = ship.Context(env, ship.Deps(), common.Output(stdout=sys.stderr))
        attest = stage_adapters.Adapters(ctx, control).verify_products
    images, reports = observed_archives(source, token, pins, production, expected_template, binding, session_target,
                                       control["sha"], attest, opener, fetch, now, framed=framed)
    result = {"schema_version": binding["schema_version"], "profile": "staging", "run_id": control["run_id"], "run_attempt": control["run_attempt"],
            "source_sha": control["sha"], "binding_sha256": pin, **session_target,
            "restored_deployment_sha256": binding["restored_deployment_sha256"], "restored_spec_sha256": binding["restored_spec_sha256"],
            "attested_images": images, "archived_component_observations": reports,
            "effective_database_users_verified": framed, "provider_writes": 0}
    if previous_run:
        result["preflight_run_id"] = expected["run_id"]
        result["preflight_receipt_sha256"] = common.sha256_value(expected)
    return result


def dispatch_binding(env):
    proof, pin = preflight.dispatch_review(env, "stage-restore-observe")
    preflight.reviewed_fingerprints(proof, pin)
    raw = env["RESTORE_OBSERVATION"].encode("utf-8")
    require(0 < len(raw) <= 512, BIND)
    value = common.loads_strict(raw, code=BIND)
    common.exact_keys(value, {"preflight_run_id", "restored_deployment_sha256", "restored_spec_sha256"}, BIND)
    run_id = common.require_run_id(value["preflight_run_id"], BIND)
    receipt = preflight.receipt({"sha": proof["source_sha"], "run_id": run_id, "run_attempt": 1}, proof, pin, ROLES)
    return {"schema_version": 2, "fingerprints": proof, "preflight": receipt,
            "restored_deployment_sha256": common.require_sha256(value["restored_deployment_sha256"], BIND),
            "restored_spec_sha256": common.require_sha256(value["restored_spec_sha256"], BIND)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--binding", type=Path)
    source.add_argument("--dispatch-observe", action="store_true")
    parser.add_argument("--expected-sha256")
    args = parser.parse_args(argv)
    try:
        if args.dispatch_observe:
            require(args.expected_sha256 is None, BIND)
            binding = dispatch_binding(os.environ)
            pin = common.sha256_value(binding)
        else:
            with args.binding.open("rb") as reader:
                raw = reader.read(16385)
            require(len(raw) <= 16384, BIND)
            binding = common.loads_strict(raw, code=BIND)
            pin = common.require_sha256(args.expected_sha256, BIND)
        root = contract.ROOT / "release/deployment"
        result = verify(os.environ, binding, pin,
                        common.load_json(root / "ship-target-staging.json", "target-invalid:staging-pins"),
                        common.load_json(root / "ship-target.json", "target-invalid:production"),
                        common.load_json(contract.TEMPLATE_PATH, "target-invalid:staging-template", canonical=False),
                        previous_run=args.dispatch_observe)
        if args.dispatch_observe:
            frame = {"fingerprints": binding["fingerprints"], "observation": result}
            print(history.ARCHIVE_PREFIX.decode("ascii") + common.sha256_value(frame) + " " +
                  common.canonical_payload_bytes(frame).decode("ascii"))
        else:
            print(json.dumps(result, sort_keys=True))
        return 0
    except common.ReleaseError as error:
        print("staging restore session archives refused: " + error.code, file=sys.stderr)
    except Exception:
        print("staging restore session archives refused: unavailable or invalid evidence", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
