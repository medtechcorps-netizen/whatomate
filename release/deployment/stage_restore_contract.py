"""Public, owner-reviewed restore preflight fields. No provider or credential access."""
from datetime import datetime, timezone
import re

import ship_common as common
from stage_contract import require

HASH_FIELDS = ("review_sha256", "team_sha256", "app_id_sha256", "vpc_id_sha256", "valkey_id_sha256",
               "original_target_sha256", "proposed_target_sha256", "source_postgres_id_sha256",
               "restored_postgres_id_sha256", "restored_name_sha256", "restored_created_at_sha256",
               "deployment_id_sha256", "source_spec_sha256", "source_updated_sha256", "fork_har_sha256")


ENDPOINT_FIELDS = ("source_private_endpoint_sha256", "restored_private_endpoint_sha256")

def provider_instant(value):
    # API and SDK can spell the same ISO8601 instant differently; retain nanosecond precision.
    match = isinstance(value, str) and re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value)
    if not match:
        raise ValueError("invalid-timestamp")
    utc = datetime.fromisoformat(match[1] + match[3].replace("Z", "+00:00")).astimezone(timezone.utc)
    return utc, int((match[2] or "").ljust(9, "0"))


def created_fingerprint(value):
    try:
        utc, nanos = provider_instant(value)
    except (ValueError, OverflowError):
        common.fail("target-invalid:restore-created")
    return common.sha256_text(utc.strftime("%Y-%m-%dT%H:%M:%S") + f".{nanos:09d}Z")


def fingerprints(binding, source_updated_at, source_endpoint, restored_endpoint):
    plan = binding["plan"]
    handoff = plan["handoff"]
    require(handoff["proposed_stage_target_verified"] is True, "target-invalid:restore-handoff")
    require(common.sha256_text(source_updated_at) == binding["source_updated"], "target-invalid:restore-source")
    require(source_endpoint != restored_endpoint, "target-invalid:restore-endpoint")
    return {"schema_version": 2, "source_private_endpoint_sha256": common.sha256_text(source_endpoint),
            "restored_private_endpoint_sha256": common.sha256_text(restored_endpoint), "source_sha": plan["source_sha"], "review_sha256": common.sha256_value(binding),
            "team_sha256": plan["team_sha256"], "app_id_sha256": plan["app_id_sha256"], "vpc_id_sha256": handoff["vpc_id_sha256"],
            "valkey_id_sha256": plan["valkey_id_sha256"], "original_target_sha256": handoff["current_stage_target_sha256"],
            "proposed_target_sha256": handoff["proposed_stage_target_sha256"], "source_postgres_id_sha256": plan["source_postgres_id_sha256"],
            "restored_postgres_id_sha256": plan["restored_postgres_id_sha256"], "restored_name_sha256": plan["restored_name_sha256"],
            "restored_created_at_sha256": created_fingerprint(plan["pitr"]["restored_created_at"]),
            "deployment_id_sha256": plan["deployment_id_sha256"], "source_spec_sha256": binding["source_spec"],
            "source_updated_sha256": created_fingerprint(source_updated_at), "fork_har_sha256": plan["pitr"]["fork_har_sha256"]}
