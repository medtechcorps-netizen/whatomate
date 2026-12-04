"""Closed output grammar of the signed Template seed CLI. No database or provider access."""
import hashlib
import json
import re

COUNTS = ("platform_row_count", "platform_inactive_or_deleted_count", "live_organizations_without_reseller_count",
          "missing_active_superadmin_owner_membership_count", "inactive_deleted_or_nonowner_membership_count",
          "duplicate_owner_membership_group_count")


def require(condition):
    if not condition:
        raise ValueError("design-control-refused")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def aggregate(line, vocabulary):
    require(type(line) is bytes and len(line) <= 65537 and line.endswith(b"\n") and line.count(b"\n") == 1)
    body = line[:-1]
    require(0 < len(body) <= 65536 and body.startswith(b"{") and body.endswith(b"}"))
    obj = json.loads(body.decode("ascii"), object_pairs_hook=unique_pairs)
    require(type(obj) is dict)
    flags = {"diagnostic_only", "complete_visibility", "session_before_after_match", "session_disposed"}
    require(set(obj) == flags | {"version", "purpose", "writes", "permissions", "reseller"})
    require(type(obj["version"]) is int and obj["version"] == 1 and obj["purpose"] == "seed_diagnostic")
    require(obj["writes"] is False and all(obj[k] is True for k in flags))
    p = obj["permissions"]
    require(type(p) is dict and set(p) == {"state", "expected_count", "missing"})
    require(type(p["expected_count"]) is int and p["expected_count"] == len(vocabulary))
    require(type(p["missing"]) is list and len(p["missing"]) <= len(vocabulary))
    pairs = []
    conflicts = 0
    for missing in p["missing"]:
        require(type(missing) is dict and set(missing) == {"resource", "action", "deleted_conflict"})
        pair = (missing["resource"], missing["action"])
        require(all(type(item) is str for item in pair) and pair in vocabulary)
        require(type(missing["deleted_conflict"]) is bool)
        pairs.append(pair)
        conflicts += int(missing["deleted_conflict"])
    require(pairs == sorted(set(pairs)))
    require(p["state"] == ("conflict" if conflicts else "drift" if pairs else "clear"))
    r = obj["reseller"]
    validate_reseller(r)
    return {"permissions": {"state": p["state"], "expected_count": len(vocabulary),
                            "missing_count": len(pairs), "deleted_conflict_count": conflicts},
            "reseller": r, "validated_payload_sha256": sha(body)}


def validate_reseller(r):
    require(type(r) is dict and set(r) == {"state", *COUNTS})
    require(all(type(r[k]) is int and 0 <= r[k] < 2**63 for k in COUNTS))
    count, inactive, orgs, missing, invalid, duplicates = (r[k] for k in COUNTS)
    require(inactive <= count)
    drift = count == 0 or any((inactive, orgs, missing, invalid))
    require(r["state"] == ("conflict" if count > 1 or duplicates else "drift" if drift else "clear"))


def vocabulary(runner):
    raw = runner.run(["git", "show", "d3b0853cb90d49f4bae408d958489b3cb52209e4:internal/models/roles.go"])
    require(sha(raw) == "91712a392a05252f83177178eeb2888f45efce53c6f3887d743369b7a59b36af")
    roles = raw.decode("utf-8")
    constants = dict(re.findall(r'^\s*((?:Resource|Action)\w+)\s*=\s*"([^"]+)"', roles, re.M))
    defaults = roles.split("func DefaultPermissions()")[1].split("\nfunc ")[0]
    pairs = {(constants[r], constants[a]) for r, a in re.findall(r'\{Resource: (\w+), Action: (\w+),', defaults)}
    require(len(pairs) == defaults.count("{Resource:") == 141)
    return pairs


def verify_saved_counts(value):
    require(type(value) is dict and set(value) == {"permissions", "reseller", "validated_payload_sha256"})
    require(type(value["validated_payload_sha256"]) is str and re.fullmatch("[0-9a-f]{64}", value["validated_payload_sha256"]))
    p = value["permissions"]
    require(type(p) is dict and set(p) == {"state", "expected_count", "missing_count", "deleted_conflict_count"})
    require(all(type(p[k]) is int for k in ("expected_count", "missing_count", "deleted_conflict_count")) and
            p["expected_count"] == 141 and 0 <= p["deleted_conflict_count"] <= p["missing_count"] <= 141)
    require(p["state"] == ("conflict" if p["deleted_conflict_count"] else "drift" if p["missing_count"] else "clear"))
    validate_reseller(value["reseller"])
