"""Derive and review the two staging restore component commands after protected preflight."""
import copy

import ship_common as common
import stage_contract as contract
import stage_restore
from stage_restore_contract import ENDPOINT_FIELDS, HASH_FIELDS

CODE = "input-invalid:restore-component-proposal"
WEB = "omnitech-web"
JOB = common.PRE_DEPLOY_JOB
ROLES = {"staging-runtime": "rereply_app", "staging-owner": "doadmin"}
RESTORE_ROLES = {(WEB, "WHATOMATE_DATABASE__URL"): "rereply_app",
                 (JOB, "WHATOMATE_DATABASE__URL"): "rereply_app",
                 (JOB, "WHATOMATE_DATABASE__MIGRATION_URL"): "doadmin"}


def restore_spec(spec, restored_name, urls):
    """Apply the five reviewed changes to the provider's complete source AppSpec in memory."""
    common.exact_keys(urls, set(RESTORE_ROLES.values()), "restore-secret-slot")
    result = copy.deepcopy(spec)
    changes = set()
    for i, database in enumerate(result["databases"]):
        database["cluster_name"] = restored_name
        changes.add(f"/databases/{i}/cluster_name")
    for group in ("services", "jobs"):
        for i, component in enumerate(result[group]):
            for j, env in enumerate(component["envs"]):
                role = RESTORE_ROLES.get((component["name"], env["key"]))
                if role:
                    contract.require(env.get("type") == "SECRET" and env.get("scope", "RUN_TIME") == "RUN_TIME", "restore-secret-slot")
                    env["value"] = urls[role]
                    changes.add(f"/{group}/{i}/envs/{j}/value")
    contract.require(len(changes) == 5 and set(contract.spec_images.changed_leaf_pointers(spec, result)) == changes,
                     "restore-change-set")
    return result


def component_commands(session_target):
    common.exact_keys(session_target, {"restored_postgres_id_sha256", "restored_private_endpoint_sha256",
                                       "protected_preflight_sha256"}, CODE)
    for pin in session_target.values():
        common.require_sha256(pin, CODE)
    arguments = (" -restored-endpoint-sha256 " + session_target["restored_private_endpoint_sha256"]
                 + " -protected-preflight-sha256 " + session_target["protected_preflight_sha256"])
    return {WEB: "./rereply staging-restore-web" + arguments, JOB: "./rereply staging-restore-pre-deploy" + arguments}


def apply_commands(logical_spec, session_target):
    commands = component_commands(session_target)
    result = copy.deepcopy(logical_spec)
    for group, name in (("services", WEB), ("jobs", JOB)):
        components = contract.spec_images.component_map(result, group)
        contract.require(name in components, CODE)
        component = components[name]
        if name == WEB:
            contract.require("run_command" not in component or component["run_command"] == "", CODE)
        else:
            contract.require(component.get("kind") == "PRE_DEPLOY"
                             and component.get("run_command") == "./rereply rls-migrate -config config.toml", CODE)
        component["run_command"] = commands[name]
    return result


def owner_preflight(fingerprints):
    digest = common.sha256_value(fingerprints)
    stage_restore.reviewed_fingerprints(fingerprints, digest)
    contract.require(fingerprints["schema_version"] == 2, CODE)
    return {"authority": "staging-owner", "source_sha": fingerprints["source_sha"],
            "review_sha256": fingerprints["review_sha256"], "fingerprints_sha256": digest,
            "component_session_target": {"restored_private_endpoint_sha256": fingerprints["restored_private_endpoint_sha256"],
                "restored_postgres_id_sha256": fingerprints["restored_postgres_id_sha256"],
                "protected_preflight_sha256": digest}}


def review_proposal(binding, fingerprints, preflight_receipt, receipt_sha256, logical_spec, submitted_spec, *,
                    expected_proposal_sha256=None, owner=False):
    """Check a private intended payload and return only public pins, commands and status."""
    contract.require(type(binding) is dict and type(preflight_receipt) is dict, CODE)
    common.exact_keys(fingerprints, {"schema_version", "source_sha", *HASH_FIELDS, *ENDPOINT_FIELDS}, CODE)
    common.exact_int(fingerprints["schema_version"], CODE, 2, 2)
    for field in (*HASH_FIELDS, *ENDPOINT_FIELDS):
        common.require_sha256(fingerprints[field], CODE)
    source = common.require_sha1(fingerprints["source_sha"], CODE)
    plan = binding["plan"]
    review = common.sha256_value(binding)
    contract.require(review == fingerprints["review_sha256"] and source == plan["source_sha"]
                     and binding["source_spec"] == fingerprints["source_spec_sha256"]
                     and plan["restored_postgres_id_sha256"] == fingerprints["restored_postgres_id_sha256"]
                     and fingerprints["restored_private_endpoint_sha256"] != fingerprints["source_private_endpoint_sha256"], CODE)
    digest = common.sha256_value(fingerprints)
    contract.require(common.sha256_value(preflight_receipt) == common.require_sha256(receipt_sha256, CODE), CODE)
    if owner:
        expected_receipt = owner_preflight(fingerprints)
    else:
        control = {"sha": source, "run_id": common.require_run_id(preflight_receipt.get("run_id"), CODE),
                   "run_attempt": common.exact_int(preflight_receipt.get("run_attempt"), CODE, 1, 1)}
        expected_receipt = stage_restore.receipt(control, fingerprints, digest, ROLES)
    contract.require(common.canonical_payload_bytes(preflight_receipt) == common.canonical_payload_bytes(expected_receipt), CODE)
    target = expected_receipt["component_session_target"]

    # The existing preflight commits to the original logical restore target, including its secret values.
    contract.require(contract.spec_fingerprint(logical_spec) == binding["target_spec"] and
                     common.sha256_value(contract.projection(logical_spec)) == plan["planned_public_spec_sha256"], CODE)
    # Compare the entire JSON submitted, including private values, explicit defaults and the order of arrays.
    expected = apply_commands(logical_spec, target)
    contract.require(common.canonical_payload_bytes(submitted_spec) == common.canonical_payload_bytes(expected), CODE)
    proposal = {"schema_version": 1, "profile": "staging", "source_sha": source, "review_sha256": review,
            "protected_preflight_sha256": digest, "preflight_receipt_sha256": receipt_sha256,
            "logical_spec_sha256": binding["target_spec"], "logical_payload_sha256": common.sha256_value(logical_spec),
            "submitted_spec_sha256": contract.spec_fingerprint(submitted_spec),
            "submitted_payload_sha256": common.sha256_value(submitted_spec),
            "submitted_public_spec_sha256": common.sha256_value(contract.projection(submitted_spec)),
            "commands": component_commands(target), "provider_writes": 0, "update_authorized": False}
    if expected_proposal_sha256 is not None:
        contract.require(common.sha256_value(proposal) == common.require_sha256(expected_proposal_sha256, CODE), CODE)
    return proposal
