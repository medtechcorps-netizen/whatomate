"""Read component-scoped historical DEPLOY logs. No bearer credential reaches the archive host."""
from __future__ import annotations

import datetime as dt
import http.client
import re
import ssl
import time
from urllib.parse import urlsplit
import zlib

import setup
import seed_job_frame as frame

HOST = "appbuild-logs-sgp1.sgp1.digitaloceanspaces.com"
MAX_BYTES = 8 << 20
MAX_ARCHIVES = 4
MAX_LINES = 100000
MAX_FETCH_SECONDS = 60
STAMP = rb"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z"
RECORD = re.compile(rb"(" + STAMP + rb") ([^\r\n]+)\r?\n")
require = setup.require


def timestamp(value):
    require(type(value) is str and re.fullmatch(STAMP, value.encode("ascii")), "archive-time-format")
    return dt.datetime.fromisoformat(value).timestamp()


def archive_target(link):
    require(type(link) is str and 0 < len(link) < 16384 and link.isascii() and
            all(32 < ord(c) < 127 for c in link), "archive-link")
    url = urlsplit(link)
    parts = url.path.split("/")
    require(url.scheme == "https" and url.netloc == HOST and url.query and not url.fragment and
            len(parts) == 5 and parts[0] == "" and all(re.fullmatch("[a-zA-Z0-9_.-]+", s) and s not in (".", "..")
            for s in parts[1:]), "archive-origin")
    return url.path, url.path + "?" + url.query


def timeout(deadline):
    left = deadline - time.monotonic()
    require(left > 0, "archive-read-deadline")
    return min(20, left)


def download(target, cap, deadline):
    con = http.client.HTTPSConnection(HOST, 443, timeout=timeout(deadline), context=ssl.create_default_context())
    try:
        con.request("GET", target, headers={"Accept-Encoding": "identity"})
        response = con.getresponse()
        require(response.status == 200, "archive-status")
        headers = {}
        for key, value in response.getheaders():
            headers.setdefault(key.lower(), []).append(value)
        require("location" not in headers and "content-range" not in headers, "archive-response")
        encoding = headers.get("content-encoding", ["identity"])
        require(len(encoding) == 1 and encoding[0].lower() in {"identity", "gzip"}, "archive-encoding")
        lengths, transfers = headers.get("content-length", []), headers.get("transfer-encoding", [])
        require(len(lengths) <= 1 and len(transfers) <= 1 and not (lengths and transfers), "archive-framing")
        length = None
        if lengths:
            require(re.fullmatch(r"[1-9][0-9]{0,8}", lengths[0]), "archive-length")
            length = int(lengths[0])
            require(length <= cap, "archive-size-limit")
        if transfers:
            require(transfers[0].lower().strip() == "chunked", "archive-transfer")
        body = bytearray()
        while len(body) <= cap:
            left = timeout(deadline)
            if con.sock is not None:
                con.sock.settimeout(left)
            chunk = response.read1(min(65536, cap + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
        require(0 < len(body) <= cap and (length is None or length == len(body)),
                "archive-message-truncated")
        return bytes(body), encoding[0].lower()
    finally:
        con.close()


def reports(client, deployment_id, window, issued, created, vocabulary):
    deadline = time.monotonic() + min(MAX_FETCH_SECONDS, window["stop_collection"] - time.time())
    inventory = client.component_archives(deployment_id)
    require(type(inventory) is dict and set(inventory) == {"historic_urls"}, "archive-manifest")
    links = inventory["historic_urls"]
    require(type(links) is list and len(links) <= MAX_ARCHIVES, "archive-count")
    if not links:
        return []
    paths = set()
    wire_left = decoded_left = MAX_BYTES
    earliest = max(issued, window["opens"], timestamp(created))
    frames, lines = [], 0
    for link in links:
        path, target = archive_target(link)
        require(path not in paths, "duplicate-archive")
        paths.add(path)
        body, encoding = download(target, wire_left, deadline)
        wire_left -= len(body)
        if encoding == "gzip":
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            body = decoder.decompress(body, decoded_left + 1)
            require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail, "archive-gzip-closure")
        require(0 < len(body) <= decoded_left and body.endswith(b"\n"), "archive-segment-closure")
        decoded_left -= len(body)
        lines += body.count(b"\n")
        require(lines <= MAX_LINES, "archive-line-count")
        for raw in body[:-1].split(b"\n"):
            if b"REREPLY_SEED_V1" not in raw:
                continue
            require(len(raw) <= frame.MAX_LINE + 40, "archive-frame-size")
            record = RECORD.fullmatch(raw + b"\n")
            require(record and record[2].startswith(frame.FRAME_PREFIX), "unknown-archive-frame-envelope")
            at = timestamp(record[1].decode("ascii"))
            require(earliest <= at <= time.time() and at < window["stop_collection"], "frame-outside-operation")
            frames.append(record[2] + b"\n")
    return frame.frames(frames, window["id"], vocabulary)
