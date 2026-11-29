"""Read-only staging restore admission from independently reviewed fingerprints."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import do_app
import ship_common as common
import stage
import stage_contract as contract
from stage_restore_contract import ENDPOINT_FIELDS, HASH_FIELDS, created_fingerprint

require = contract.require


class InventoryClient(stage.StageClient):
    def __init__(self, source, token, pins, restored_hash, opener, *, allow_put):
        super().__init__(source, token, expected_app_id_sha256=pins["app_id_sha256"], allow_put=allow_put, opener=opener)
        self.restored_hash = restored_hash

    def _url(self, path):
        parts = path.split("/") if isinstance(path, str) else []
        if (len(parts) == 5 and parts[:3] == ["", "v2", "databases"] and parts[4] == "firewall"
                and common.UUID_RE.fullmatch(parts[3]) and common.sha256_text(parts[3]) == self.restored_hash):
            return common.API_ORIGIN + path
        return super()._url(path)

    def restored_firewall(self, identity):
        require(common.sha256_text(identity) == self.restored_hash, "target-invalid:restore-id")
        body = self._get(f"/v2/databases/{identity}/firewall", "restore-firewall")
        require(type(body) is dict and type(body.get("rules")) is list, "provider-invalid:stage-firewall")
        return body["rules"]


class ReadClient(InventoryClient):
    def __init__(self, source, token, pins, restored_hash, opener):
        super().__init__(source, token, pins, restored_hash, opener, allow_put=False)

    def put_app_once(self, spec):
        common.fail("dry-run-client-cannot-mutate")


def check_inventory(client, source, pins, production, proof):
    inventory = client.inventory()
    clusters = inventory["clusters"]
    code = "target-invalid:restore-inventory"
    require(type(clusters) is list and len(clusters) == 3, code)
    by_id = {}
    for row in clusters:
        require(type(row) is dict, code)
        identity = common.require_uuid(row.get("id"), code)
        require(identity not in by_id, code)
        by_id[identity] = row
    required = {source["postgres_id"], source["valkey_id"]}
    require(required < set(by_id) and len(set(by_id) - required) == 1, code)
    restored_id, = set(by_id) - required
    restored = by_id[restored_id]
    require(common.sha256_text(restored_id) == proof["restored_postgres_id_sha256"], code)
    name = common.exact_string(restored.get("name"), code)
    require(common.sha256_text(name) == proof["restored_name_sha256"] and
            name not in {source["postgres_name"], "rereply-staging-valkey"} and
            common.sha256_text(name) != production["postgres"]["cluster_name_sha256"] and
            created_fingerprint(restored.get("created_at")) == proof["restored_created_at_sha256"], code)
    candidate = dict(source, postgres_id=restored_id, postgres_name=name)
    require(common.sha256_value(candidate) == proof["proposed_target_sha256"], "target-invalid:restore-target")
    firewalls = inventory["firewalls"]
    common.exact_keys(firewalls, required, code)
    rules = {**firewalls, restored_id: client.restored_firewall(restored_id)}
    # All three identities were exhausted above. Apply the original staging checks to both PG/Valkey pairs.
    for target in (source, candidate):
        ids = (target["postgres_id"], target["valkey_id"])
        contract.validate_inventory(inventory["account"], inventory["apps"], [by_id[i] for i in ids],
                                    {i: rules[i] for i in ids}, target, pins, production)
    return candidate, restored["created_at"]


def check_source(client, source, template, proof, *, expected_images=None, expected_public_spec_sha256=None, include_spec=False):
    app = do_app.app_object(client.get_app())
    code = "cas-changed:restore-source"
    require(app.get("id") == source["app_id"] and app.get("default_ingress") == source["origin"] and
            not app.get("pinned_deployment"), code)
    do_app.no_transition(app)
    active = do_app.active_id(app)
    require(common.sha256_text(active) == proof["deployment_id_sha256"] and
            created_fingerprint(app.get("updated_at")) == proof["source_updated_sha256"], code)
    dep = do_app.deployment_object(client.get_deployment(active))
    require(dep.get("id") == active and dep.get("phase") == "ACTIVE", code)
    spec = app.get("spec")
    images = contract.image_set(spec)
    contract.validate_spec(spec, source, template, images)
    if expected_images is not None:
        require(images == expected_images, code)
    if expected_public_spec_sha256 is not None:
        require(common.sha256_value(contract.projection(spec)) == expected_public_spec_sha256, code)
    for value in (spec, dep.get("spec"), app["active_deployment"].get("spec", spec)):
        require(contract.spec_fingerprint(value) == proof["source_spec_sha256"], code)
    require(do_app.migration_succeeded(dep, job_name=common.PRE_DEPLOY_JOB, web_digest=images["web"]), code)
    roles = {db["name"]: db["db_user"] for db in spec["databases"]}
    require(roles == {"staging-runtime": "rereply_app", "staging-owner": "doadmin"} and
            all(db["db_name"] == "rereply" for db in spec["databases"]), code)
    return (roles, spec) if include_spec else roles


def reviewed_fingerprints(proof, expected_sha256):
    code = "input-invalid:restore-fingerprints"
    require(type(proof) is dict and type(proof.get("schema_version")) is int and proof["schema_version"] in (1, 2), code)
    fields = HASH_FIELDS + (ENDPOINT_FIELDS if proof["schema_version"] == 2 else ())
    common.exact_keys(proof, {"schema_version", "source_sha", *fields}, code)
    if proof["schema_version"] == 2:
        require(proof["source_private_endpoint_sha256"] != proof["restored_private_endpoint_sha256"], code)
    for field in fields:
        common.require_sha256(proof[field], "input-invalid:restore-fingerprints")
    common.require_sha1(proof["source_sha"], code)
    require(common.sha256_value(proof) ==
            common.require_sha256(expected_sha256, "input-invalid:restore-fingerprints"), "input-invalid:restore-review")


def admit(env, proof, expected_sha256, pins, production, template):
    # Consume only the existing protected-stage inputs before client construction. No owner profile is read.
    token = env.pop("STAGING_DO_TOKEN", None)
    target_raw = env.pop("STAGING_TARGET_JSON", None)
    contract.validate_environment(env)
    require(not any(key.startswith("STAGING_") for key in env), "context-invalid:stage-mixed-secrets")
    require(env.get("SHIP_MODE") == "stage" and env.get("SHIP_DRILL", "none") == "none" and
            not any(env.get(k) for k in ("SHIP_TARGET_RELEASE", "PLAN_TARGET_RELEASE", "PLAN_TARGET_MANIFEST_SHA256")),
            "input-invalid:stage-mode")
    control = common.validate_context(env)
    require(env.get("GITHUB_JOB") == "deploy-staging", "context-invalid:stage-job")
    reviewed_fingerprints(proof, expected_sha256)
    require(proof["source_sha"] == control["sha"], "input-invalid:restore-review")
    source = contract.validate_target(common.loads_strict(common.exact_string(target_raw, "target-invalid:staging-target"),
                                      code="target-invalid:staging-target"), pins, production, template)
    check_original_target(source, proof, pins)
    return control, source, token


def check_original_target(source, proof, pins):
    require(common.sha256_value(source) == proof["original_target_sha256"] and pins["team_uuid_sha256"] == proof["team_sha256"] and
            all(common.sha256_text(source[k]) == proof[f] for k, f in (("app_id", "app_id_sha256"), ("vpc_id", "vpc_id_sha256"),
                ("valkey_id", "valkey_id_sha256"), ("postgres_id", "source_postgres_id_sha256"))), "target-invalid:restore-source")


def verify(env, proof, expected_sha256, pins, production, template, *, opener=None):
    control, source, token = admit(env, proof, expected_sha256, pins, production, template)
    client = ReadClient(source, token, pins, proof["restored_postgres_id_sha256"], opener)
    try:
        for _ in range(2):
            check_inventory(client, source, pins, production, proof)
            roles = check_source(client, source, template, proof)
    finally:
        client.scrub()
    return receipt(control, proof, expected_sha256, roles)


def receipt(control, proof, expected_sha256, roles):
    result = {"schema_version": 1, "profile": "staging", "run_id": control["run_id"], "run_attempt": control["run_attempt"],
            "source_sha": control["sha"], "review_sha256": proof["review_sha256"], "fingerprints_sha256": expected_sha256,
            "source_deployment_verified": True, "three_cluster_inventory_verified": True, "staging_team_verified": True,
            "configured_database_roles": roles,
            "effective_database_users_verified": False, "update_authorized": False, "provider_writes": 0}
    if proof["schema_version"] == 2:
        result["component_session_target"] = {"restored_private_endpoint_sha256": proof["restored_private_endpoint_sha256"],
            "restored_postgres_id_sha256": proof["restored_postgres_id_sha256"], "protected_preflight_sha256": expected_sha256}
    return result


def require_owner(env):
    code = "context-invalid:restore-dispatch"
    common.validate_context(env)
    owner_id = env.get("GITHUB_REPOSITORY_OWNER_ID", "")
    require(re.fullmatch(r"[1-9][0-9]{0,19}", owner_id) is not None and env.get("GITHUB_ACTOR_ID") == owner_id
            and all(env.get(key) == common.APPROVER_LOGIN for key in
                    ("GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR", "GITHUB_REPOSITORY_OWNER")), code)


def dispatch_review(env, mode="stage-restore-preflight"):
    """Only the owner can run this separate, read-only operation in the staging release job."""
    code = "context-invalid:restore-dispatch"
    require_owner(env)
    require(not env.get("STAGE_RESTORE_ARCHIVE_RUN"), code)
    require(mode in ("stage-restore-preflight", "stage-restore-observe") and
            (mode == "stage-restore-observe") == bool(env.get("RESTORE_OBSERVATION")) and
            env.get("GITHUB_JOB") == "deploy-staging" and env.get("RELEASE_INPUT_MODE") == mode
            and env.get("SHIP_MODE") == "stage" and env.get("SHIP_DRILL") == "none"
            and not any(env.get(key) for key in ("SHIP_TARGET_RELEASE", "CANDIDATE_B64", "CANDIDATE_SHA256",
                        "PLAN_LATEST_RELEASE", "PLAN_LATEST_MANIFEST_SHA256")), code)
    raw = env.get("RESTORE_FINGERPRINTS", "").encode("utf-8")
    require(0 < len(raw) <= 16384, "input-invalid:restore-fingerprints")
    proof = common.loads_strict(raw, code="input-invalid:restore-fingerprints")
    require(type(proof) is dict and proof.get("schema_version") == 2, "input-invalid:restore-fingerprints")
    return proof, common.require_sha256(env.get("RESTORE_PREFLIGHT_SHA256"), "input-invalid:restore-review")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fingerprints", type=Path)
    source.add_argument("--dispatch-preflight", action="store_true")
    parser.add_argument("--expected-sha256")
    args = parser.parse_args(argv)
    try:
        root = contract.ROOT
        if args.dispatch_preflight:
            require(args.expected_sha256 is None, "input-invalid:restore-review")
            proof, expected = dispatch_review(os.environ)
        else:
            expected = common.require_sha256(args.expected_sha256, "input-invalid:restore-review")
            with args.fingerprints.open("rb") as file:
                data = file.read(16385)
            require(len(data) <= 16384, "input-invalid:restore-fingerprints")
            proof = common.loads_strict(data, code="input-invalid:restore-fingerprints")
        pins = common.load_json(root / "release/deployment/ship-target-staging.json", "target-invalid:staging-pins")
        production = common.load_json(root / "release/deployment/ship-target.json", "target-invalid:production")
        template = common.load_json(contract.TEMPLATE_PATH, "target-invalid:staging-template", canonical=False)
        result = verify(os.environ, proof, expected, pins, production, template)
        if args.dispatch_preflight:
            print("REREPLY_STAGING_RESTORE_PREFLIGHT_V1 " + common.sha256_value(result) + " " +
                  common.canonical_payload_bytes(result).decode("ascii"))
        else:
            print(json.dumps(result, sort_keys=True))
        return 0
    except common.ReleaseError as error:
        print("staging-restore-preflight: refused: " + error.code, file=sys.stderr)
    except Exception:
        print("staging-restore-preflight: refused: invalid or unavailable input", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
