"""Verify owner-preserved PostgreSQL fork observations offline.

The minimized HAR 1.2 contains log.version and log.entries. Each entry keeps
startedDateTime, time (duration in milliseconds), request.method, request.url
and response.status. When an operation needs its JSON body, keep the projected
JSON string under request.postData.text or response.content.text.
Cluster readbacks retain database.{id,name,engine,version,region,status}.
The create request retains name and backup_restore.database_name (and optionally
backup_created_at). Firewall bodies retain rules[].{type,value}. Only the
post-delete not_found readback needs its error id. Exclude unrelated fields.
"""
import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from uuid import UUID


class EvidenceError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def load_json(data):
    try:
        return json.loads(data, object_pairs_hook=unique, parse_float=Decimal,
                          parse_constant=lambda _: require(False, "non-finite number"))
    except (UnicodeError, json.JSONDecodeError):
        raise EvidenceError("invalid JSON") from None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pinned(data, expected):
    require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected)
            and digest(data) == expected, "independent digest mismatch")
    return load_json(data)


def fields(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys()
            and value.keys() <= set(required) | set(optional), "invalid minimized fields")
    return value


def utc(stamp):
    require(isinstance(stamp, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", stamp),
        "invalid timestamp")
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise EvidenceError("invalid timestamp") from None


def stamp(moment):
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def canonical_id(value):
    require(isinstance(value, str), "invalid cluster ID")
    try:
        require(str(UUID(value)) == value, "invalid cluster ID")
    except ValueError:
        raise EvidenceError("invalid cluster ID") from None
    return value


def body(envelope):
    fields(envelope, ("text",), ("mimeType",))
    require(isinstance(envelope["text"], str), "missing projected JSON body")
    return load_json(envelope["text"])


API = "https://api.digitalocean.com/v2/databases"


def event(entry):
    fields(entry, ("startedDateTime", "time", "request", "response"))
    start = utc(entry["startedDateTime"])
    duration = entry["time"]
    require(type(duration) in (int, Decimal) and 0 <= duration <= 86_400_000,
            "HAR response duration missing or invalid")
    micros = Decimal(duration) * 1000
    require(micros == micros.to_integral_value(), "unsupported time precision")
    end = start + timedelta(microseconds=int(micros))
    request = fields(entry["request"], ("method", "url"), ("postData",))
    response = fields(entry["response"], ("status",), ("content",))
    method, url, status = request["method"], request["url"], response["status"]
    require(type(status) is int and 100 <= status <= 599, "invalid HTTP status")
    require(isinstance(url, str) and (url == API or url.startswith(API + "/")),
            "unexpected evidence endpoint")
    firewall = url.endswith("/firewall")
    resource = url.removesuffix("/firewall") if firewall else url
    cluster_id = None if resource == API else canonical_id(resource[len(API) + 1:])
    if firewall:
        require(cluster_id and method in ("GET", "PUT") and ("postData" in request) == (method == "PUT"),
                "unexpected trusted-source operation")
        return start, end, method + "-firewall", cluster_id, status, request, response
    require((method == "POST" and cluster_id is None and "postData" in request)
            or (method in ("GET", "DELETE") and cluster_id and "postData" not in request),
            "unexpected operation")
    return start, end, method, cluster_id, status, request, response


def cluster(response):
    record = fields(body(response.get("content")), ("database",))["database"]
    fields(record, ("id", "name", "engine", "version", "region", "status"))
    canonical_id(record["id"])
    require(all(isinstance(v, str) and v for v in record.values()), "invalid cluster projection")
    return record


def seconds(start, end):
    delta = end - start
    total = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return Decimal(total) / 1_000_000


def trusted_sources(observations, fork_id, app_hash):
    """Identify the fork's first recorded firewall change and its app-only readback."""
    require(isinstance(app_hash, str) and re.fullmatch("[a-f0-9]{64}", app_hash),
            "missing reviewed production app fingerprint")
    first = confirmed = None
    for _, end, method, cid, status, request, response in observations:
        require(cid == fork_id, "trusted-source target differs from fork")
        writing = method == "PUT-firewall"
        if writing:
            require("content" not in response, "omit firewall update response body")
        if status >= 400:
            require("content" not in response, "omit firewall error body")
        else:
            require(status == (204 if writing else 200), "unexpected firewall response")
        if writing or status == 200:
            projection = body(request["postData"] if writing else response.get("content"))
            rules = fields(projection, ("rules",))["rules"]
            require(type(rules) is list, "invalid firewall rules")
            for rule in rules:
                fields(rule, ("type", "value"))
                require(all(isinstance(value, str) for value in rule.values()), "invalid firewall rule")
            if writing or first is not None:
                require(len(rules) == 1 and rules[0]["type"] == "app"
                        and digest(canonical_id(rules[0]["value"]).encode()) == app_hash,
                        "trusted sources differ from the single production app")
        if writing:
            if status == 204 and first is None:
                first = end
            confirmed = None
        elif status == 200 and first is not None:
            confirmed = end
    require(first is not None and confirmed is not None, "missing accepted firewall update or subsequent readback")
    return {"app_id_sha256": app_hash, "first_update_accepted_utc": stamp(first),
            "app_only_readback_utc": stamp(confirmed)}


def verify(archive_bytes, archive_sha256, target_bytes, target_sha256, source_id_sha256, *, require_app_firewall=False):
    archive = pinned(archive_bytes, archive_sha256)
    target = pinned(target_bytes, target_sha256)
    postgres = target["postgres"]
    log = fields(fields(archive, ("log",))["log"], ("version", "entries"))
    require(log["version"] == "1.2" and isinstance(log["entries"], list), "invalid HAR")
    entries = [event(entry) for entry in log["entries"]]
    require(len(entries) >= 4, "missing operation evidence")
    require(all(a[1] <= b[0] for a, b in zip(entries, entries[1:])),
            "nonsequential timing evidence")
    _, _, method, source_id, status, _, response = entries[0]
    require(method == "GET" and status == 200 and digest(source_id.encode()) == source_id_sha256,
            "source lookup or independent source ID mismatch")
    source = cluster(response)
    require(source["id"] == source_id and source["engine"] == "pg"
            and source["version"] == postgres["version"] and source["region"] == postgres["region"]
            and digest(source["name"].encode()) == postgres["cluster_name_sha256"],
            "source differs from production target")
    start, accepted, method, _, status, request, response = entries[1]
    require(method == "POST" and status == 201, "missing accepted fork request")
    creation = fields(body(request["postData"]), ("name", "backup_restore"))
    backup = fields(creation["backup_restore"], ("database_name",), ("backup_created_at",))
    require(backup["database_name"] == source["name"], "fork parent differs from source")
    fork = cluster(response)
    require(fork["name"] == creation["name"] and fork["name"] != source["name"]
            and fork["id"] != source_id and fork["engine"] == "pg"
            and fork["version"] == source["version"], "fork target mismatch")
    online = accepted if fork["status"] == "online" else None
    deleted = absent = None
    firewall = []
    failed_polls = failed_deletes = disposal_polls = 0
    for observation in entries[2:]:
        _, end, method, cluster_id, status, _, response = observation
        require(cluster_id == fork["id"] and absent is None, "unexpected observation target or order")
        if method.endswith("-firewall"):
            require(deleted is None and failed_deletes == 0, "trusted-source operation after disposal started")
            firewall.append(observation)
        elif method == "GET" and deleted is None:
            if status == 200:
                seen = cluster(response)
                require(all(seen[k] == fork[k] for k in fork if k != "status"),
                        "poll differs from accepted fork")
                if seen["status"] == "online" and online is None:
                    online = end
            else:
                require(not 200 <= status < 300, "unsupported poll response")
                require("content" not in response, "omit error body from minimized poll")
                failed_polls += 1
        elif method == "DELETE" and deleted is None:
            require(online is not None, "disposal before observed online")
            require("content" not in response, "omit delete response body")
            if status == 204:
                deleted = end
            else:
                require(not 200 <= status < 300, "unsupported delete response")
                failed_deletes += 1
        else:
            require(method == "GET" and deleted is not None, "unexpected disposal operation")
            disposal_polls += 1
            if status == 404:
                error = fields(body(response.get("content")), ("id",))
                require(error["id"] == "not_found", "post-delete provider result mismatch")
                absent = end
            elif status == 200:
                seen = cluster(response)
                require(all(seen[k] == fork[k] for k in fork if k != "status"),
                        "disposal poll differs from accepted fork")
            else:
                require(not 200 <= status < 300 and "content" not in response,
                        "unexpected disposal readback")
    require(online is not None and deleted is not None and absent is not None,
            "incomplete online or disposal evidence")
    require(start.date() == deleted.date(), "disposal acceptance was on another UTC day")
    elapsed = seconds(start, online)
    access = ({"trusted_sources": trusted_sources(firewall, fork["id"], target.get("app_id_sha256"))}
              if firewall or require_app_firewall else {})
    return {"scope": "fork request to observed online, same-day delete acceptance and subsequent absence",
            "archive_sha256": archive_sha256, "ship_target_sha256": target_sha256,
            "source_id_sha256": source_id_sha256, "fork_id_sha256": digest(fork["id"].encode()),
            "request_utc": stamp(start), "first_observed_online_utc": stamp(online),
            "elapsed_seconds": str(elapsed), "elapsed_minutes_rounded_6dp": f"{elapsed / 60:.6f}",
            "delete_accepted_utc": stamp(deleted), "absence_confirmed_utc": stamp(absent),
            "absence_confirmed_same_utc_day": start.date() == absent.date(),
            "failed_polls_before_delete": failed_polls, "failed_delete_attempts": failed_deletes,
            "post_delete_polls": disposal_polls, **access}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--ship-target", type=Path, required=True)
    parser.add_argument("--ship-target-sha256", required=True)
    parser.add_argument("--source-id-sha256", required=True)
    parser.add_argument("--require-app-firewall", action="store_true",
                        help="also require the fork's recorded app-only trusted-source update and readback")
    args = parser.parse_args()
    try:
        result = verify(args.archive.read_bytes(), args.archive_sha256, args.ship_target.read_bytes(),
                        args.ship_target_sha256, args.source_id_sha256, require_app_firewall=args.require_app_firewall)
    except EvidenceError as exc:
        parser.exit(1, f"Evidence refused. {exc}\n")
    except (KeyError, TypeError, AttributeError, OSError, ValueError, OverflowError):
        parser.exit(1, "Evidence refused. Malformed or unavailable input.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
