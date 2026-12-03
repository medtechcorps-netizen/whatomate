"""Authenticate the completed owner-dispatched staging preflight against its exact GitHub job."""
import re

import record_transport
import ship_common as common
import stage_restore as preflight
import stage_restore_overlay as overlay

CODE = "input-invalid:restore-run-receipt"
PREFIX = b"REREPLY_STAGING_RESTORE_PREFLIGHT_V1 "
ARCHIVE_PREFIX = b"REREPLY_STAGING_RESTORE_OBSERVATION_V1 "


def dispatch_inputs(proof, approved_pin):
    preflight.reviewed_fingerprints(proof, approved_pin)
    preflight.require(proof["schema_version"] == 2, CODE)
    return {"mode": "stage-restore-preflight", "drill": "none", "target_release": "",
            "restore_fingerprints": common.canonical_payload_bytes(proof).decode("ascii"), "restore_preflight_sha256": approved_pin}


def read_frame(get, run_id, source, prefix):
    run_id = common.require_run_id(run_id, CODE)
    common.require_sha1(source, CODE)
    preflight.require(prefix in (PREFIX, ARCHIVE_PREFIX), CODE)
    base = "/repos/" + common.REPOSITORY + "/actions/"

    def document(path):
        return common.loads_strict(get(base + path), code=CODE)

    def admitted_run():
        run = document("runs/" + run_id)
        repo = run["repository"]
        owner = repo["owner"]
        preflight.require(repo["id"] == record_transport.REPOSITORY_ID and repo["full_name"] == common.REPOSITORY
                          and run["head_repository"]["id"] == repo["id"] and owner["type"] == "User"
                          and owner["login"] == common.APPROVER_LOGIN and type(owner["id"]) is int and owner["id"] > 0, CODE)
        for actor in (run["actor"], run["triggering_actor"]):
            preflight.require(actor["type"] == "User" and actor["login"] == owner["login"] and actor["id"] == owner["id"], CODE)
        preflight.require(run["id"] == int(run_id) and type(run["run_attempt"]) is int and run["run_attempt"] == 1
                          and run["path"] == common.SHIP_WORKFLOW_PATH and run["event"] == "workflow_dispatch"
                          and run["head_branch"] == "main" and run["head_sha"] == source
                          and run["status"] == "completed" and run["conclusion"] == "success", CODE)
        return run["id"], run["run_attempt"], run["head_sha"], run["workflow_id"], owner["id"], run["updated_at"]

    original = admitted_run()
    jobs = document("runs/" + run_id + "/attempts/1/jobs?per_page=100")
    roster = jobs["jobs"]
    preflight.require(type(roster) is list and 1 <= len(roster) <= 100 and jobs["total_count"] == len(roster), CODE)
    active = [job for job in roster if job["conclusion"] != "skipped"]
    preflight.require(len(active) == 1, CODE)
    job = active[0]
    job_id = common.require_run_id(job["id"], CODE)
    preflight.require(job["name"] == "Release staging" and job["status"] == "completed" and job["conclusion"] == "success"
                      and job["run_id"] == original[0] and job["run_attempt"] == 1 and job["head_sha"] == source, CODE)
    steps = [s for s in job["steps"] if s["name"] == "Verify and deploy staging"]
    preflight.require(len(steps) == 1 and (steps[0]["status"],steps[0]["conclusion"]) == ("completed","success"), CODE)
    log = get(base + "jobs/" + job_id + "/logs")
    preflight.require(0 < len(log) <= 1024 * 1024, CODE)
    timestamp = rb"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z "
    framed = [line for line in log.splitlines() if re.match(timestamp + prefix, line)]
    preflight.require(len(framed) == 1, CODE)
    digest, wire = re.sub(timestamp + prefix, b"", framed[0], count=1).split(b" ", 1)
    value = common.loads_strict(wire, code=CODE)
    preflight.require(wire == common.canonical_payload_bytes(value) and digest == common.sha256_value(value).encode("ascii"), CODE)
    preflight.require(admitted_run() == original, CODE)
    return {"run_id": run_id, "run_attempt": 1, "job_id": job_id, "receipt": value, "receipt_sha256": digest.decode("ascii")}


def collect(get, run_id, proof, approved_pin):
    dispatch_inputs(proof, approved_pin)
    result = read_frame(get, run_id, proof["source_sha"], PREFIX)
    control = {"run_id": result["run_id"], "run_attempt": 1, "sha": proof["source_sha"]}
    expected = preflight.receipt(control, proof, approved_pin, overlay.ROLES)
    preflight.require(result["receipt_sha256"] == common.sha256_value(expected), CODE)
    return result
