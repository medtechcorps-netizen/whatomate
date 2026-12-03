"""Persist the owner attempt and validate provider acceptance of the exact staging app update."""
import os

import do_app
import ship_common as common
import stage_contract as contract
import stage_restore_overlay as overlay

CODE = "input-invalid:restore-submission"
require = contract.require


def sync_directory(folder):
    if os.name != "nt":
        parent = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)


def reserve(path, value):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(common.canonical_file_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)


def response_spec_matches(observed, submitted):
    accepted = contract.projection(observed, private_values=True)
    wanted = contract.projection(submitted, private_values=True)
    for group in ("services", "jobs"):
        components = {component["name"]: component for component in wanted[group]}
        for component in accepted[group]:
            target = {e["key"]: e["value"] for e in components[component["name"]]["envs"]}
            for env in component["envs"]:
                if (component["name"], env["key"]) in overlay.RESTORE_ROLES:
                    value = env["value"]
                    if value.startswith("EV[") and value.endswith("]"):
                        env["value"] = target[env["key"]]
    return common.canonical_payload_bytes(accepted) == common.canonical_payload_bytes(wanted)


def response_identity(raw, source, record, submitted):
    app = do_app.app_object(raw)
    require(app.get("id") == source["app_id"] and not app.get("pinned_deployment") and
            app.get("default_ingress", source["origin"]) == source["origin"], CODE)
    require(response_spec_matches(app.get("spec"), submitted), CODE)
    accepted = contract.spec_fingerprint(app["spec"])
    identities = set()
    for name in ("active_deployment", "pending_deployment", "in_progress_deployment"):
        item = app.get(name)
        if item is None:
            continue
        require(type(item) is dict, CODE)
        observed = common.sha256_text(common.require_uuid(item.get("id"), CODE))
        if observed == record["source_deployment_sha256"]:
            require(name == "active_deployment", CODE)
        else:
            if "spec" in item:
                require(contract.spec_fingerprint(item["spec"]) == accepted, CODE)
            identities.add(observed)
    require(len(identities) == 1, CODE)
    return {"deployment_sha256": identities.pop(), "accepted_spec_sha256": accepted}
