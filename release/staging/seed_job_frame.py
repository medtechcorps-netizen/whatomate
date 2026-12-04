"""Staging-only fixed child command and verification of its authenticated component output."""
import base64
import binascii
from dataclasses import dataclass
import hashlib
import re
import shlex

import seed_job_output

WINDOW_ENV = "REREPLY_SEED_INSTALLATION_ID"
FRAME_PREFIX = b"REREPLY_SEED_V1 "
MAX_LINE = 1024
MAX_PAYLOAD = 65537
CHUNK = 512
MAX_CHUNKS = ((MAX_PAYLOAD + 2) // 3 * 4 + CHUNK - 1) // CHUNK
MAX_STREAM = 4 * 1024 * 1024
_UUID = rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# The child and capture filters each leave only an empty status file. Report
# bytes travel in pipes and shell memory. The extra captured byte detects overflow.
_SCRIPT = r"""set -eu
set -f
exec 2>/dev/null
PATH=/usr/bin:/bin
LC_ALL=C
export PATH LC_ALL
umask 077
window=$REREPLY_SEED_INSTALLATION_ID
case "$window" in ????????-????-????-????-????????????) ;; *) exit 1 ;; esac
case "$window" in *[!0-9a-f-]*) exit 1 ;; esac
flat=$(printf '%s' "$window" | tr -d '-')
[ "${#flat}" -eq 32 ] || exit 1
tmp=$(mktemp -d) || exit 1
trap 'rm -f "$tmp/child" "$tmp/capture"; rmdir "$tmp"' 0
trap 'exit 1' HUP INT TERM
encoded=$(
  { ./rereply catalog-snapshot -seed-diff -mode json 2>/dev/null && : >"$tmp/child"; } |
  { head -c 65538 && : >"$tmp/capture"; } |
  base64 -w 0
)
[ -f "$tmp/child" ] && [ -f "$tmp/capture" ] || exit 1
size=$(printf '%s' "$encoded" | base64 -d | wc -c)
[ "$size" -gt 0 ] && [ "$size" -le 65537 ] || exit 1
digest=$(printf '%s' "$encoded" | base64 -d | sha256sum)
digest=${digest%% *}
process=$(od -An -v -N16 -tx1 /dev/urandom | tr -d ' \n')
[ "${#process}" -eq 32 ] && [ "${#digest}" -eq 64 ] || exit 1
prefix="REREPLY_SEED_V1 $window $process"
count=$(( (${#encoded} + 511) / 512 ))
printf '%s\n' "$encoded" | fold -w 512 | (
  i=0
  while IFS= read -r part; do
    printf '%s DATA %d %s\n' "$prefix" "$i" "$part" || exit 1
    i=$((i+1))
  done
  [ "$i" -eq "$count" ]
) || exit 1
printf '%s OK %d %d %s\n' "$prefix" "$count" "$size" "$digest"
"""
COMMAND = "/bin/sh -c " + shlex.quote(_SCRIPT)


@dataclass(frozen=True)
class FramedReport:
    process: str
    payload_sha256: str
    aggregate: dict


def require(condition):
    if not condition:
        raise ValueError("seed-frame-invalid")


def decimal(field, maximum):
    require(re.fullmatch(rb"0|[1-9][0-9]{0,5}", field))
    value = int(field)
    require(value <= maximum)
    return value


def frames(lines, window_id, vocabulary):
    """Read complete LF-terminated component frames; return only validated aggregates.

    An interrupted producer can have trailing DATA without OK. A distinct complete
    retry can qualify. Never combine chunks of different processes or windows.
    The caller authenticates the deployment, command and component log channel.
    """
    require(isinstance(window_id, str) and re.fullmatch(_UUID.decode("ascii"), window_id))
    window = window_id.encode("ascii")
    pending = {}
    complete = {}
    total = 0
    for line in lines:
        require(type(line) is bytes and 0 < len(line) <= MAX_LINE and line.endswith(b"\n"))
        total += len(line)
        require(total <= MAX_STREAM)
        fields = line[:-1].split(b" ")
        require(len(fields) in (6, 7) and fields[0]+b" " == FRAME_PREFIX and fields[1] == window)
        process = fields[2]
        require(re.fullmatch(rb"[0-9a-f]{32}", process) and process not in complete)
        if process not in pending:
            pending[process] = []
        parts = pending[process]
        if fields[3] == b"DATA":
            require(len(fields) == 6 and len(parts) < MAX_CHUNKS and decimal(fields[4], MAX_CHUNKS) == len(parts))
            chunk = fields[5]
            require(0 < len(chunk) <= CHUNK and len(chunk) % 4 == 0 and
                    re.fullmatch(rb"[A-Za-z0-9+/]+={0,2}", chunk))
            require(not parts or (len(parts[-1]) == CHUNK and b"=" not in parts[-1]))
            parts.append(chunk)
            continue
        require(fields[3] == b"OK" and len(fields) == 7 and parts and decimal(fields[4], MAX_CHUNKS) == len(parts))
        size = decimal(fields[5], MAX_PAYLOAD)
        require(size > 0 and re.fullmatch(rb"[0-9a-f]{64}", fields[6]))
        encoded = b"".join(parts)
        try:
            raw = base64.b64decode(encoded, validate=True)
        except binascii.Error:
            raise ValueError("seed-frame-invalid") from None
        digest = hashlib.sha256(raw).hexdigest()
        require(len(raw) == size and base64.b64encode(raw) == encoded and digest.encode("ascii") == fields[6])
        try:
            result = seed_job_output.aggregate(raw, vocabulary)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ValueError("seed-frame-invalid") from None
        name = process.decode("ascii")
        complete[process] = FramedReport(name, digest, result)
        del pending[process]
    return list(complete.values())
