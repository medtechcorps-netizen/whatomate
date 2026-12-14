#!/usr/bin/env python3
"""Owner-run staging setup. Never imports a production token or copies a database.

All child output is captured, including failures. Only fixed codes and public
fingerprints are emitted. A private journal is saved BEFORE each provider write;
an interrupted write requires read-only reconciliation, never an automatic retry.
"""
from __future__ import annotations

import argparse
import base64
import copy
from contextlib import contextmanager
from datetime import timedelta
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "release" / "deployment"))
import release_record
import schema_change
import ship_records
import do_app
import ship_common
import stage_contract
import stage_fixture
import stage_restore_contract
import stage_restore_overlay

REPOSITORY = "medtechcorps-netizen/whatomate"
CONTEXT = "rereply-staging"
ACTIVE_RELEASE_STATUSES = ("queued", "in_progress", "waiting", "pending", "requested")
MIN_PRODUCT_SHA = "cfcc085b11f87cbffa887f1ad7390f1ca6ba0f6b"
AMBIENT = ("DIGITALOCEAN_ACCESS_TOKEN", "DIGITALOCEAN_TOKEN", "DIGITALOCEAN_CONTEXT",
           "DO_ACCESS_TOKEN", "DO_TOKEN", "DOCTL_CONTEXT", "DOCTL_CONFIG", "DOCTL_API_URL", "DOCTL_ACCESS_TOKEN")
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"ghcr\.io/medtechcorps-netizen/rereply-(?:release-(?:web|meta-relay|gmail-relay)|staging-(?:graph-stub|bootstrap))@sha256:[0-9a-f]{64}")
SECRET_NAMES = ("encryption_key", "jwt", "admin_password", "stub_control_key", "stub_access_token",
                "stub_app_secret", "webhook_verify", "messenger_secret", "messenger_verify",
                "instagram_secret", "instagram_verify", "gmail_encryption", "gmail_setup", "gmail_secret",
                "page_inbound", "page_outbound")


class Refused(Exception):
    """Reason codes only; never attach caller/provider text."""


def require(condition, code):
    if not condition:
        raise Refused(code)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def object_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "duplicate-json-key")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError):
        raise Refused("invalid-json") from None


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value and uuid.UUID(value).int != 0
    except ValueError:
        return False


def one(value):
    if isinstance(value, list):
        require(len(value) == 1, "provider-shape")
        value = value[0]
    require(isinstance(value, dict), "provider-shape")
    return value


restore_spec = stage_restore_overlay.restore_spec


def read_restore_input(path, limit, runner):
    path = private_path(path, runner.root)
    require(path.is_file(), "restore-audit-file")
    check_private_state(path, runner)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, "restore-audit-file-size")
    return raw


def read_fork_audit(path, pin, started_at, runner):
    require(isinstance(pin, str) and SHA.fullmatch(pin), "restore-audit-pin")
    raw = read_restore_input(path, 8 * 1024 * 1024, runner)
    require(hashlib.sha256(raw).hexdigest() == pin, "restore-audit-file-pin")
    require(isinstance(started_at, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", started_at),
            "restore-audit-start-time")
    return object_json(raw), pin, started_at


def verify_fork_audit(audit, source, restored):
    """Bind an independently pinned, contemporaneous HTTP archive to both inventory reads."""
    document, pin, started_at = audit
    endpoint = "https://api.digitalocean.com/v2/databases"
    def timestamp(value):
        try:
            return stage_restore_contract.provider_instant(value)
        except (ValueError, OverflowError):
            raise Refused("restore-audit-timestamp") from None

    def body(content):
        require(content["mimeType"].split(";", 1)[0].strip().lower() == "application/json",
                "restore-audit-json")
        raw = content["text"]
        if content.get("encoding") == "base64":
            raw = base64.b64decode(raw, validate=True)
        else:
            require("encoding" not in content, "restore-audit-encoding")
        return object_json(raw)

    def identity(observed, live):
        require(all(observed[key] == live[key] for key in ("id", "name", "engine", "region", "private_network_uuid"))
                and str(observed["version"]) == str(live["version"]) == "17"
                and timestamp(observed["created_at"]) == timestamp(live["created_at"]), "restore-audit-cluster")
        return timestamp(observed["created_at"])

    try:
        entries = document["log"]["entries"]
        require(document["log"]["version"] == "1.2" and type(entries) is list and 2 <= len(entries) <= 64, "restore-audit-har")
        source_reads, creates = [], []
        for entry in entries:
            req = entry["request"]
            if req["method"] == "GET" and req["url"] == endpoint + "/" + source["id"]:
                source_reads.append(entry)
            if req["method"] not in ("GET", "HEAD", "OPTIONS"):
                require(req["method"] == "POST" and req["url"] == endpoint, "restore-audit-exchange")
                creates.append(entry)
        require(len(source_reads) == len(creates) == 1, "restore-audit-exchange")
        read, create = source_reads[0], creates[0]
        require(read["response"]["status"] == 200 and create["response"]["status"] == 201, "restore-audit-status")
        original = body(read["response"]["content"])["database"]
        accepted = body(create["response"]["content"])["database"]
        request = body(create["request"]["postData"])
        original_created, restored_created = identity(original, source), identity(accepted, restored)
        require(request["name"] == restored["name"] and all(request[key] == accepted[key] == original[key]
                for key in ("engine", "version", "region", "private_network_uuid")), "restore-audit-target")
        restore = request["backup_restore"]
        require(set(restore) == {"database_name", "backup_created_at"} and restore["database_name"] == source["name"],
                "restore-audit-source")
        start = timestamp(started_at)
        expected_point = (start[0] - timedelta(hours=1), 0)
        recovery = expected_point[0].strftime("%Y-%m-%dT%H:%M:%SZ")
        require(timestamp(restore["backup_created_at"]) == expected_point and original_created <= expected_point
                and start <= restored_created and start <= timestamp(read["startedDateTime"]) <= timestamp(create["startedDateTime"]),
                "restore-audit-time")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        raise Refused("restore-audit-shape") from None
    return {"evidence": "pinned-fork-http-archive", "fork_har_sha256": pin, "drill_started_at": started_at,
            "recovery_point": recovery, "fork_requested_at": create["startedDateTime"], "restored_created_at": restored["created_at"]}


def private_path(path, root=ROOT):
    path = Path(path).expanduser().absolute()
    for item in (path, *path.parents):
        require(not item.is_symlink(), "private-path-symlink")
        try:
            attributes = getattr(item.lstat(), "st_file_attributes", 0)
        except FileNotFoundError:
            attributes = 0
        # Windows junctions (including broken targets) are reparse points but
        # not always symlinks. lstat must run even when exists() would be false.
        require(not attributes & 0x400, "private-path-reparse-point")
        require(not (item / ".git").exists(), "private-path-in-checkout")
    require(not path.resolve().is_relative_to(root.resolve()), "private-path-in-checkout")
    return path


def private_directory(path, runner):
    # Never remove inherited ACLs from an arbitrary/shared parent such as C:\
    # or the user's home. This is a dedicated directory chosen for this kit.
    require(path.name == "rereply-staging", "private-directory-must-be-rereply-staging")
    require(not path.exists() or not any(path.iterdir()), "private-directory-not-empty")
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Replace the whole DACL: removing inheritance alone leaves explicit
        # Everyone/Users grants in place on an existing directory.
        literal = str(path).replace("'", "''")
        script = """$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl=[Security.AccessControl.DirectorySecurity]::new()
$acl.SetOwner($sid)
$acl.SetAccessRuleProtection($true,$false)
$rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
$acl.AddAccessRule($rule)
[IO.Directory]::SetAccessControl('""" + literal + "', $acl)\n"
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded])
    else:
        path.chmod(0o700)


def check_private_state(path, runner):
    require(path.parent.name == "rereply-staging", "private-directory-must-be-rereply-staging")
    if os.name == "nt":
        literals = ",".join("'" + str(p).replace("'", "''") + "'" for p in (path.parent, path))
        script = """$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
foreach ($path in @(""" + literals + """)) {
  if ([IO.Directory]::Exists($path)) { $acl=[IO.Directory]::GetAccessControl($path) }
  else { $acl=[IO.File]::GetAccessControl($path) }
  if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid) { exit 2 }
  $allow=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object { $_.AccessControlType -eq 'Allow' }
  if (-not $allow -or @($allow | Where-Object { $_.IdentityReference.Value -ne $sid }).Count -ne 0) { exit 2 }
}
"""
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        runner.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded])
    else:
        for item in (path.parent, path):
            require(item.stat().st_uid == os.getuid() and item.stat().st_mode & 0o077 == 0, "private-state-access")


def save_private(path, value):
    # Parent directory has already had inheritance removed before any secret exists.
    require(path.parent.is_dir() and not path.is_symlink(), "private-state-path")
    fd, temporary = tempfile.mkstemp(prefix=".staging-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def parse_doctl_config(raw, *, allow_defaults=False):
    """Extract a strict scalar auth block, never execute doctl's command defaults.

    doctl v1.164 auth init/switch serializes every command default and uses the
    top-level `context` key. Normalization discards those defaults before any
    API call; ordinary setup accepts only the resulting minimal configuration.
    """
    require(len(raw) < 65536 and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", raw), "staging-config-shape")
    seen, contexts = set(), {}
    section, current = None, None
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        require("\t" not in line, "staging-config-shape")
        if line[0].isspace():
            require(section is not None, "staging-config-shape")
            if section == "auth-contexts":
                match = re.fullmatch(r"[ ]{2,4}([a-zA-Z0-9_-]+):[ ]*([a-zA-Z0-9_-]+|\"[a-zA-Z0-9_-]+\"|'[a-zA-Z0-9_-]+')[ ]*", line)
                require(match is not None, "staging-config-shape")
                name, token = match.groups()
                require(name not in contexts, "staging-config-duplicate")
                contexts[name] = token.strip('"').strip("'")
            else:
                require(allow_defaults and section not in {"context", "access-token", "api-url"}, "staging-config-shape")
            continue
        match = re.fullmatch(r"([a-z0-9][a-z0-9_-]*):[ ]*(.*)", line)
        require(match is not None, "staging-config-shape")
        key, value = match.groups()
        require(key not in seen, "staging-config-duplicate")
        seen.add(key)
        section = key
        if key == "auth-contexts":
            require(not value, "staging-config-shape")
            continue
        # Reject the former invented key, even in normalization: doctl ignores
        # it, so it must never provide apparent authority for another context.
        require(key != "current-context", "staging-config-context-key")
        if key not in {"access-token", "context", "api-url"}:
            require(allow_defaults, "staging-config-shape")
            continue
        if value.startswith(('"', "'")):
            require(len(value) >= 2 and value[-1] == value[0], "staging-config-shape")
            value = value[1:-1]
        require(not any(char in value for char in ('"', "'", "\\", "#")), "staging-config-shape")
        if key == "context":
            current = value
        elif key == "access-token":
            require(value == "", "staging-config-global-token")
        else:
            require(value in {"", "https://api.digitalocean.com"}, "staging-config-api")
    # v1.164 auth switch adds default=true to its display map and writes that
    # map back. It is not a credential: the global token must still be empty,
    # and default must not be selected. Never allow any other second context.
    if allow_defaults and contexts.get("default") == "true":
        del contexts["default"]
    require(list(contexts) == [CONTEXT] and current == CONTEXT, "staging-config-contexts")
    return contexts[CONTEXT]


def check_doctl_config(path):
    require(path.is_file() and not path.is_symlink(), "staging-config-missing")
    parse_doctl_config(path.read_text(encoding="utf-8"))


def normalize_doctl_config(path, team_sha256, runner):
    """Owner-invoked local rewrite; account identity is the only provider read."""
    require(not any(name in os.environ for name in AMBIENT), "ambient-digitalocean-credential")
    path = private_path(path)
    require(path.name == "doctl.yaml", "staging-config-filename")
    require(isinstance(team_sha256, str) and SHA.fullmatch(team_sha256), "staging-team-hash")
    require(path.is_file(), "staging-config-missing")
    check_private_state(path, runner)
    original = path.read_bytes()
    token = parse_doctl_config(original.decode("utf-8"), allow_defaults=True)
    normalized = ('access-token: ""\napi-url: https://api.digitalocean.com\n'
                  'auth-contexts:\n  ' + CONTEXT + ': ' + token + '\ncontext: ' + CONTEXT + '\n').encode()
    fd, name = tempfile.mkstemp(prefix=".staging-doctl-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(normalized)
            stream.flush()
            os.fsync(stream.fileno())
        check_private_state(temporary, runner)
        check_doctl_config(temporary)
        # Only this minimal file reaches doctl. Original command defaults,
        # alternate endpoints, tracing or config overrides are never consumed.
        account = one(runner.do(temporary, "account", "get"))
        team = account.get("team", {})
        require(account.get("status") == "active" and team.get("name") == "ReReply Staging" and
                isinstance(team.get("uuid"), str) and digest(team["uuid"]) == team_sha256, "wrong-staging-team")
        check_private_state(path, runner)
        require(path.read_bytes() == original, "staging-config-changed")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


@contextmanager
def maintenance_lock(path):
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        yield
    finally:
        path.unlink()


class Runner:
    def __init__(self, root=ROOT):
        self.root = root

    def run(self, args, *, input=None, timeout=180):
        env = dict(os.environ)
        for name in list(env):
            if name.startswith(("WHATOMATE_", "STUB_", "META_RELAY_", "GMAIL_RELAY_")):
                del env[name]
        env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GIT_TERMINAL_PROMPT="0")
        try:
            process = subprocess.run(args, input=input, capture_output=True, cwd=self.root,
                                     env=env, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            raise Refused("command-failed-or-ambiguous") from None
        require(process.returncode == 0 and len(process.stdout) <= 16 * 1024 * 1024, "command-failed-or-ambiguous")
        return process.stdout

    def git(self, *args):
        return self.run(["git", *args]).decode().strip()

    def release_idle(self, reason="staging-release-active-or-unknown"):
        for status in ACTIVE_RELEASE_STATUSES:
            value = object_json(self.run(["gh", "api", "--hostname", "github.com",
                f"repos/{REPOSITORY}/actions/workflows/ship.yml/runs?status={status}&per_page=1"]))
            require(type(value) is dict and type(value.get("total_count")) is int and value["total_count"] == 0 and
                    value.get("workflow_runs") == [], reason)

    def do(self, config, *args, input=None):
        raw = self.run(["doctl", "--config", str(config), "--context", CONTEXT,
                        "--api-url", "https://api.digitalocean.com", "--http-retry-max", "0", "--interactive=false", "--output", "json", *args], input=input)
        return object_json(raw) if raw.strip() else None

    def health(self, origin):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        for path, status in (("/health", 200), ("/ready", 200), ("/meta-relay/livez", 204),
                             ("/meta-relay/readyz", 204), ("/gmail-relay/livez", 204), ("/gmail-relay/readyz", 204)):
            try:
                with opener.open(origin + path, timeout=15) as response:
                    require(response.status == status, "health-failed")
            except Exception:
                raise Refused("health-failed") from None


class LocalGh(release_record.Gh):
    """Reuse the record verifier without exporting the owner's gh credential."""
    def __init__(self, runner):
        self.repo = REPOSITORY
        self.runner = runner

    def _run(self, args, *, code):
        return self.runner.run(["gh", *args])


class StagingProduct(NamedTuple):
    """The product fields kept in the staging owner's private setup record."""
    release: str
    kind: str
    sha: str
    images: dict[str, str]
    manifest_sha256: str
    deployed_at: str
    previous: str | None
    rolled_back_from: str | None
    db_change: bool | str
    document: dict


def signed_product(runner, expected_main, *, tag=None, stored=None):
    gh = shutil.which("gh")
    git = shutil.which("git")
    require(gh and git, "staging-release-tools-missing")
    # The reader isolates its subprocess configuration. Supply the logged-in
    # account in memory, as the ordinary release caller does with its job token.
    token = runner.run([gh, "auth", "token", "--hostname", "github.com"]).decode("ascii").strip()
    with tempfile.TemporaryDirectory(prefix="staging-records-") as folder:
        history = ship_records.read_staging(
            runner.root, gh_binary=Path(gh).resolve(), git_binary=Path(git).resolve(),
            token=token, scratch_dir=Path(folder).resolve() / "records", selected_tag=tag,
            deadline=time.monotonic() + ship_records.transport.STAGING_HISTORY_SECONDS)
    require(expected_main == history.inventory.main_sha == runner.git("rev-parse", "origin/main"), "stale-main-reference")
    entry = history.chain.entries[history.selected.index]
    if stored is not None:
        # Setup can resume after another release, including a restore with
        # the same product SHA. Preserve its last matching SHA and image set.
        matches = [item for item in history.chain.entries if
                   item.sha == stored.get("sha") and dict(item.images) == stored.get("images")]
        require(matches, "private-product-record-not-verified")
        entry = matches[-1]
    document = ship_common.loads_strict(entry.record.raw)
    return StagingProduct(entry.release, entry.kind, entry.sha, dict(entry.images), entry.record.manifest_sha256,
                          entry.deployed_at, entry.previous, entry.rolled_back_from,
                          document.get("db_change", False), document)


class Setup:
    def __init__(self, runner, config, target, images, state_path):
        self.runner, self.config = runner, Path(config)
        self.target, self.images, self.state_path = target, images, Path(state_path)
        if self.state_path.exists():
            check_private_state(self.state_path, runner)
        self.state = object_json(self.state_path.read_bytes()) if self.state_path.exists() else None
        self.production = object_json((runner.root / "release/deployment/ship-target.json").read_bytes())
        self.staging_pins = object_json((runner.root / "release/deployment/ship-target-staging.json").read_bytes())
        self.template = object_json((runner.root / "release/staging/app-spec.template.yaml").read_bytes())

    def preflight(self, *, reconciling=None):
        require(not any(name in os.environ for name in AMBIENT), "ambient-digitalocean-credential")
        check_doctl_config(self.config)
        r, t = self.runner, self.target
        require(not r.git("status", "--porcelain", "--untracked-files=all"), "checkout-dirty")
        head = r.git("rev-parse", "HEAD")
        require(COMMIT.fullmatch(head) and head == r.git("rev-parse", "origin/main"), "checkout-not-main")
        remote = object_json(r.run(["gh", "api", f"repos/{REPOSITORY}/commits/main"]))
        require(remote.get("sha") == head, "checkout-not-current-main")
        require(t.get("schema_version") == 1 and SHA.fullmatch(t.get("team_sha256", "")), "target-shape")
        require(all(canonical_uuid(t.get(key)) for key in ("postgres_id", "valkey_id", "vpc_id")), "target-resource-id")
        require(t.get("postgres_id") != t.get("valkey_id"), "target-clusters")
        account = one(r.do(self.config, "account", "get"))
        team = account.get("team", {})
        require(account.get("status") == "active" and team.get("name") == "ReReply Staging" and
                isinstance(team.get("uuid"), str) and digest(team["uuid"]) == t["team_sha256"], "wrong-staging-team")
        apps = r.do(self.config, "apps", "list")
        clusters = r.do(self.config, "databases", "list")
        require(isinstance(apps, list) and isinstance(clusters, list), "provider-inventory-shape")
        require(all(isinstance(a, dict) and isinstance(a.get("id"), str) and
                    digest(a["id"]) != self.production["app_id_sha256"] for a in apps), "production-app-visible")
        require(all(isinstance(c, dict) and isinstance(c.get("name"), str) and
                    digest(c["name"]) != self.production["postgres"]["cluster_name_sha256"] for c in clusters), "production-cluster-visible")
        self.apps = apps
        self.cluster_inventory = clusters
        self.clusters = {}
        for key, engine, name in (("postgres_id", "pg", "rereply-staging-pg"),
                                  ("valkey_id", "valkey", "rereply-staging-valkey")):
            candidates = [c for c in clusters if c.get("id") == t[key]]
            require(len(candidates) == 1, "staging-cluster-missing")
            cluster = candidates[0]
            require(cluster.get("engine") == engine and cluster.get("name") == name and cluster.get("status") == "online" and
                    cluster.get("region") == "sgp1" and cluster.get("private_network_uuid") == t["vpc_id"], "staging-cluster-shape")
            if engine == "pg":
                require(str(cluster.get("version")) == "17", "staging-postgres-version")
            self.clusters[key] = cluster
        if self.state:
            require(self.state.get("schema_version") == 1 and self.state.get("target") == t, "private-target-drift")
            pending = self.state.get("pending_operation")
            require(not pending or pending == reconciling, "operation-needs-reconciliation")
        return head

    def verify_images(self):
        r, images = self.runner, self.images
        head = r.git("rev-parse", "HEAD")
        stored = None
        if self.state is not None:
            stored = self.state.get("product")
            require(type(stored) is dict, "private-product-record-not-verified")
        source = images.get("source_sha", "")
        require(COMMIT.fullmatch(source), "staging-image-source")
        r.git("merge-base", "--is-ancestor", source, "HEAD")
        gh = LocalGh(r)
        for component in ("graph-stub", "bootstrap"):
            image = images.get(component, "")
            prefix = f"ghcr.io/{REPOSITORY.split('/')[0]}/rereply-staging-{component}@sha256:"
            require(IMAGE.fullmatch(image) and image.startswith(prefix), "staging-image-reference")
            workflow = ".github/workflows/staging-images.yml"
            gh._verify("oci://" + image,
                       gh.signer_flags(workflow, source, source, release_record.SLSA_PREDICATE),
                       gh.signer_identity(workflow, source, source), code="attestation-unverified:staging-image")
        self.latest = signed_product(r, head, stored=stored)
        r.git("merge-base", "--is-ancestor", MIN_PRODUCT_SHA, self.latest.sha)
        require(not schema_change.check(r.root, self.latest.sha, source), "bootstrap-schema-differs")
        return self.latest

    def firewall(self, cluster_id):
        rules = self.runner.do(self.config, "databases", "firewalls", "list", cluster_id)
        require(isinstance(rules, list) and rules, "trusted-sources-empty")
        require(all(isinstance(rule, dict) and rule.get("type") in {"ip_addr", "app"} and
                    isinstance(rule.get("value"), str) for rule in rules), "trusted-sources-shape")
        return rules

    def checkpoint(self, operation):
        self.state["pending_operation"] = operation
        save_private(self.state_path, self.state)

    def completed(self):
        self.state.pop("pending_operation", None)
        save_private(self.state_path, self.state)

    def postgres_endpoint(self, cluster_id, *, private):
        args = ["databases", "connection", cluster_id]
        if private:
            args.append("--private")
        connection = one(self.runner.do(self.config, *args))
        host, port = connection.get("host"), connection.get("port")
        require(connection.get("ssl") is True and isinstance(host, str) and host, "database-connection")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            host = host.removesuffix(".")
            require(len(host) <= 253 and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                                            for label in host.split(".")), "database-connection")
        else:
            require("%" not in host, "database-connection")
            host = f"[{address}]" if address.version == 6 else str(address)
        if isinstance(port, str) and re.fullmatch(r"[0-9]{1,5}", port):
            port = int(port)
        require(type(port) is int and 0 < port <= 65535, "database-connection")
        return f"{host.lower()}:{port}"

    def postgres_urls(self, cluster_id, endpoint):
        urls = {}
        for user in ("doadmin", "rereply_app"):
            credential = one(self.runner.do(self.config, "databases", "user", "get", cluster_id, user))
            require(credential.get("name") == user and isinstance(credential.get("password"), str) and credential["password"], "database-user")
            password = urllib.parse.quote(credential["password"], safe="")
            urls[user] = f"postgresql://{user}:{password}@{endpoint}/rereply?sslmode=require"
        return urls

    def db(self, operator_ip):
        require(self.state is None, "bootstrap-state-exists")
        try:
            address = ipaddress.ip_address(operator_ip)
        except ValueError:
            raise Refused("operator-ip-invalid") from None
        require(not self.apps, "staging-team-already-has-apps")
        for key in ("postgres_id", "valkey_id"):
            rules = self.firewall(self.target[key])
            allowed = any(rule["type"] == "ip_addr" and address in ipaddress.ip_network(rule["value"], strict=False) for rule in rules)
            require(allowed, "add-operator-ip-in-database-console")
        generated = {name: secrets.token_urlsafe(36) for name in SECRET_NAMES}
        pg = self.target["postgres_id"]
        pg_public = self.postgres_urls(pg, self.postgres_endpoint(pg, private=False))
        pg_private = self.postgres_urls(pg, self.postgres_endpoint(pg, private=True))
        valkey = one(self.runner.do(self.config, "databases", "connection", self.target["valkey_id"], "--private"))
        require(isinstance(valkey.get("uri"), str) and valkey["uri"].startswith("rediss://"), "valkey-tls-required")
        self.state = {"schema_version": 1, "target": self.target, "images": self.images, "product": self.latest._asdict(),
                      "secrets": generated, "database_private": pg_private, "redis_url": valkey["uri"],
                      "canary": {"namespace": "rereply-staging-" + secrets.token_hex(8),
                                 "admin_email": "staging-admin@rereply.invalid", "admin_password": generated["admin_password"],
                                 "stub_app_id": "900000000000001", "stub_phone_id": "900000000000002", "stub_waba_id": "900000000000003",
                                 "stub_control_key": generated["stub_control_key"], "stub_access_token": generated["stub_access_token"],
                                 "stub_app_secret": generated["stub_app_secret"]}}
        private_directory(self.state_path.parent, self.runner)
        self.checkpoint("bootstrap")
        config = self.runtime_config(pg_public)
        # /dev/stdin avoids a world-readable bind mount for uid 65532 and
        # never places connection strings in argv, container env or a TOML file.
        self.runner.run(["docker", "run", "--rm", "-i", "--platform", "linux/amd64",
                         self.images["bootstrap"], "-config", "/dev/stdin"], input=config.encode(), timeout=1200)
        self.runner.run(["docker", "run", "--rm", "-i", "--platform", "linux/amd64",
                         ship_common.IMAGE_REPOSITORY["web"] + "@" + self.latest.images["web"], "rls-migrate", "-config", "/dev/stdin"], input=config.encode(), timeout=1200)
        self.state["database_verified"] = True
        self.completed()

    def runtime_config(self, urls):
        values = {"app": {"environment": "staging", "encryption_key": self.state["secrets"]["encryption_key"]},
                  "database": {"url": urls["rereply_app"], "migration_url": urls["doadmin"], "runtime_role": "rereply_app", "rls_enabled": True},
                  "default_admin": {"email": self.state["canary"]["admin_email"], "password": self.state["secrets"]["admin_password"], "full_name": "Synthetic staging administrator"}}
        return "\n".join("[" + section + "]\n" + "\n".join(key + " = " + json.dumps(value) for key, value in entries.items()) for section, entries in values.items())

    def build_spec(self, product_images=None):
        s, t = self.state, self.target
        require(s and s.get("database_verified"), "database-not-verified")
        values = {**s["secrets"], "vpc_id": t["vpc_id"], "pg_name": self.clusters["postgres_id"]["name"],
                  "runtime_url": s["database_private"]["rereply_app"], "migration_url": s["database_private"]["doadmin"],
                  "redis_url": s["redis_url"], "admin_email": s["canary"]["admin_email"],
                  "stub_accounts": json.dumps([{"business_account_id": s["canary"]["stub_waba_id"], "phone_number_id": s["canary"]["stub_phone_id"], "display_phone_number": "+15555550101"}]),
                  "stub_app_id": s["canary"]["stub_app_id"], "allowlist": "", "reply_enabled": "false"}
        organization = s["canary"].get("klinik_organization_id")
        if organization is not None:
            require(canonical_uuid(organization), "canary-organization-invalid")
            values.update(allowlist=organization, reply_enabled="true")
        def fill(value):
            if isinstance(value, str) and value.startswith("@@") and value.endswith("@@"):
                require(value[2:-2] in values, "template-placeholder")
                return values[value[2:-2]]
            if isinstance(value, dict):
                return {key: fill(item) for key, item in value.items()}
            if isinstance(value, list):
                return [fill(item) for item in value]
            return value
        spec = fill(self.template)
        images = s["product"]["images"] if product_images is None else product_images
        refs = {key: ship_common.IMAGE_REPOSITORY[key] + "@" + value for key, value in images.items()}
        refs["graph-stub"] = self.images["graph-stub"]
        for component in spec["services"] + spec["jobs"]:
            kind = {"omnitech-web": "web", "rereply-rls-migrate": "web"}.get(component["name"], component["name"])
            ref = refs[kind]
            require(IMAGE.fullmatch(ref), "image-reference")
            repository, sha = ref.split("@")
            component["image"] = {"registry_type": "GHCR", "registry": "ghcr.io",
                                  "repository": repository.removeprefix("ghcr.io/"), "digest": sha,
                                  "deploy_on_push": {"enabled": False}}
        return spec

    @staticmethod
    def env_projection(spec):
        result = {}
        for component in spec.get("services", []) + spec.get("jobs", []):
            require(component["name"] not in result, "duplicate-component")
            envs = component.get("envs", [])
            require(len({item["key"] for item in envs}) == len(envs), "duplicate-env")
            # doctl omits zero-value strings while serializing its typed AppSpec.
            # Only an absent GENERAL value means empty; explicit null stays null.
            result[component["name"]] = sorted((item["key"], item.get("scope", "RUN_TIME"), item.get("type", "GENERAL"),
                                               None if item.get("type") == "SECRET" else
                                               item.get("value", "") if item.get("type", "GENERAL") == "GENERAL" else item.get("value")) for item in envs)
        return result

    def verify_spec(self, actual, expected):
        require(self.env_projection(actual) == self.env_projection(expected), "non-secret-env-drift")
        require(actual.get("name") == expected["name"] and actual.get("region") == expected["region"] and
                actual.get("vpc") == expected["vpc"] and not actual.get("domains"), "staging-spec-drift")
        require(not any(actual.get(key) for key in ("workers", "static_sites", "functions", "envs")), "staging-unexpected-component")
        def ingress_projection(ingress):
            require(isinstance(ingress, dict), "staging-ingress-drift")
            projected = copy.deepcopy(ingress)
            for rule in projected.get("rules", []):
                component = rule.get("component", {})
                # The provider may omit false/empty defaults in GET responses.
                # Preserve every other leaf, including extra routing rules.
                if component.get("preserve_path_prefix") is False:
                    del component["preserve_path_prefix"]
                if component.get("rewrite") == "":
                    del component["rewrite"]
            return projected
        require(ingress_projection(actual.get("ingress")) == ingress_projection(expected["ingress"]), "staging-ingress-drift")
        databases = actual.get("databases", [])
        require(isinstance(databases, list) and len(databases) == len(expected["databases"]), "staging-database-drift")
        for wanted in expected["databases"]:
            matches = [item for item in databases if item.get("name") == wanted["name"]]
            require(len(matches) == 1 and all(matches[0].get(key) == value for key, value in wanted.items()), "staging-database-drift")
        for group in ("services", "jobs"):
            observed = {item["name"]: item for item in actual.get(group, [])}
            require(set(observed) == {item["name"] for item in expected[group]}, "staging-component-set-drift")
            for item in expected[group]:
                live = observed.get(item["name"], {})
                image = live.get("image", {})
                require(not image.get("tag") and not image.get("registry_credentials") and
                        not image.get("deploy_on_push", {}).get("enabled"), "staging-image-drift")
                require(all(image.get(key) == item["image"][key] for key in ("registry_type", "registry", "repository", "digest")), "staging-image-drift")
                require(not any(live.get(key) for key in ("git", "github", "gitlab", "bitbucket", "dockerfile_path", "source_dir", "build_command", "routes")), "staging-component-source-drift")
                require(not any(live.get(key) for key in ("autoscaling", "log_destinations", "volumes")), "staging-component-drift")
                require(live.get("instance_count") == item["instance_count"] and live.get("instance_size_slug") == item["instance_size_slug"], "staging-component-size-drift")
                if group == "jobs":
                    require(live.get("kind") == "PRE_DEPLOY" and live.get("run_command") == item["run_command"], "staging-job-drift")
                else:
                    # Main HTTP listeners use the default service-name LAN route.
                    # Only absent/empty additional ports are equivalent on GET.
                    internal_ports = live.get("internal_ports", [])
                    require(type(internal_ports) is list and internal_ports == item["internal_ports"] == [], "staging-service-drift")
                    require(live.get("http_port") == item["http_port"] and live.get("protocol", "HTTP") == "HTTP" and
                            (live.get("health_check") or {}).get("http_path") == item["health_check"]["http_path"] and not live.get("run_command"), "staging-service-drift")

    def restore_inventory(self, restored_id, app_id):
        t = self.target
        by_id = {cluster.get("id"): cluster for cluster in self.cluster_inventory}
        require(len(self.cluster_inventory) == 3 and set(by_id) == {t["postgres_id"], t["valkey_id"], restored_id}
                and len({cluster["name"] for cluster in by_id.values()}) == 3, "restore-cluster-inventory")
        restored = by_id[restored_id]
        require(restored.get("engine") == "pg" and str(restored.get("version")) == "17" and
                restored.get("status") == "online" and restored.get("region") == "sgp1" and
                restored.get("private_network_uuid") == t["vpc_id"] and
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", restored["name"]), "restore-postgres-shape")
        require([app.get("id") for app in self.apps] == [app_id], "restore-app-inventory")
        for cluster_id in by_id:
            rules = self.firewall(cluster_id)
            require([(rule["type"], rule["value"]) for rule in rules] == [("app", app_id)], "restore-firewall")
        return restored

    def restore_observation(self, app_id, *, ordinary_target=None):
        """Compare the live and exact active specs, including provider secret representations."""
        app = one(self.runner.do(self.config, "apps", "get", app_id))
        require(app.get("id") == app_id and not any(app.get(key) for key in (
                "pending_deployment", "in_progress_deployment", "pinned_deployment")), "restore-app-transition")
        origin = stage_contract.stage_origin(app.get("default_ingress"), self.production["default_ingress_sha256"])
        require(digest(origin) == self.state.get("origin_sha256"), "restore-app-origin")
        active = app.get("active_deployment") or {}
        require(canonical_uuid(active.get("id")) and active.get("phase") == "ACTIVE", "restore-active-deployment")
        dep = one(self.runner.do(self.config, "apps", "get-deployment", app_id, active["id"]))
        require(dep.get("id") == active["id"] and dep.get("phase") == "ACTIVE", "restore-active-deployment")
        spec = app.get("spec")
        images = stage_contract.image_set(spec)
        if ordinary_target is None:
            before = stage_contract.projection(spec)
            expected = stage_contract.projection(self.build_spec(product_images=images))
            require(ship_common.canonical_payload_bytes(before) == ship_common.canonical_payload_bytes(expected),
                    "restore-source-template")
        else:
            stage_contract.validate_spec(spec, ordinary_target, self.template, images)
        material = stage_contract.spec_fingerprint(spec)
        require(material == stage_contract.spec_fingerprint(dep.get("spec")), "restore-active-spec-drift")
        if "spec" in active:
            require(material == stage_contract.spec_fingerprint(active["spec"]), "restore-active-spec-drift")
        require(do_app.migration_succeeded(dep, job_name="rereply-rls-migrate", web_digest=images["web"]),
                "restore-source-migration")
        return spec, images, (active["id"], material, app.get("updated_at"))

    def restore_plan(self, team_hash, restored_id, *, fork_audit=None, proposed_stage_target=None, component_preflight=None,
                     owner_components=False):
        require(component_preflight is None or (fork_audit and proposed_stage_target), "restore-component-preflight-arguments")
        require(not owner_components or (fork_audit and proposed_stage_target and component_preflight is None),
                "restore-owner-component-arguments")
        plan, binding, logical = self.restore_material(team_hash, restored_id, fork_audit=fork_audit,
                                                       proposed_stage_target=proposed_stage_target)
        if component_preflight is not None or owner_components:
            try:
                if owner_components:
                    receipt = stage_restore_overlay.owner_preflight(plan["protected_preflight"])
                    pin = ship_common.sha256_value(receipt)
                else:
                    path, pin = component_preflight
                    receipt = ship_common.loads_strict(read_restore_input(path, 16384, self.runner),
                                                       code="input-invalid:restore-component-receipt")
                require(type(receipt) is dict and type(receipt.get("component_session_target")) is dict,
                        "restore-component-preflight-receipt")
                submitted = stage_restore_overlay.apply_commands(logical, receipt["component_session_target"])
                proposal = stage_restore_overlay.review_proposal(binding, plan["protected_preflight"], receipt, pin, logical,
                                                                submitted, owner=owner_components)
            except ship_common.ReleaseError as exc:
                raise Refused(exc.code) from None
            plan["component_command_proposal"] = proposal
            plan["component_command_proposal_sha256"] = ship_common.sha256_value(proposal)
        return plan

    def restore_material(self, team_hash, restored_id, *, fork_audit=None, proposed_stage_target=None):
        """Only the plan is public. The intended update stays in process memory."""
        try:
            pins = stage_contract.validate_pins(self.staging_pins, self.production)
            require(team_hash == pins["team_uuid_sha256"] == self.target.get("team_sha256"), "restore-team")
            state = self.state or {}
            app_id = state.get("app_id")
            require(canonical_uuid(app_id) and digest(app_id) == pins["app_id_sha256"], "restore-app-id")
            require(canonical_uuid(restored_id) and restored_id not in (app_id, self.target.get("postgres_id"),
                    self.target.get("valkey_id"), self.target.get("vpc_id")), "restore-cluster-id")
            head = self.preflight()
            restored = self.restore_inventory(restored_id, app_id)
            restored_name = restored["name"]
            audit = read_fork_audit(*fork_audit, self.runner) if fork_audit else None
            pitr = verify_fork_audit(audit, self.clusters["postgres_id"], restored) if audit else None
            require(state.get("images") == self.images, "staging-image-change-requires-review")
            self.verify_images()
            spec, images, observation = self.restore_observation(app_id)
            target_hashes = {}
            if proposed_stage_target:
                require(pitr, "restore-target-needs-fork-audit")
                current = stage_fixture.export_target(state, pins, self.production, self.template)
                stage_contract.validate_spec(spec, current, self.template, images)
                expected = {**current, "postgres_id": restored_id, "postgres_name": restored_name}
                candidate = object_json(read_restore_input(proposed_stage_target, 1024 * 1024, self.runner))
                require(ship_common.canonical_payload_bytes(candidate) == ship_common.canonical_payload_bytes(expected),
                        "restore-proposed-stage-target")
                target_hashes = {"current_stage_target_sha256": ship_common.sha256_value(current),
                                 "proposed_stage_target_sha256": ship_common.sha256_value(candidate)}
            source_id = self.target["postgres_id"]
            source_endpoint = self.postgres_endpoint(source_id, private=True)
            restored_endpoint = self.postgres_endpoint(restored_id, private=True)
            require(source_endpoint != restored_endpoint, "restore-endpoint-alias")
            urls = self.postgres_urls(restored_id, restored_endpoint)
            planned = restore_spec(spec, restored_name, urls)
            require(head == self.preflight(), "restore-inventory-changed")
            again = self.restore_inventory(restored_id, app_id)
            require(restored_name == again["name"], "restore-inventory-changed")
            if audit:
                require(pitr == verify_fork_audit(audit, self.clusters["postgres_id"], again), "restore-inventory-changed")
            require(observation == self.restore_observation(app_id)[2], "restore-observation-changed")
            plan = {"schema_version": 1, "mode": "restore-switch-plan", "source_sha": head,
                    "team_sha256": team_hash, "app_id_sha256": digest(app_id),
                    "deployment_id_sha256": digest(observation[0]), "source_postgres_id_sha256": digest(source_id),
                    "restored_postgres_id_sha256": digest(restored_id), "restored_name_sha256": digest(restored_name),
                    "valkey_id_sha256": digest(self.target["valkey_id"]), "images": images,
                    "before_public_spec_sha256": ship_common.sha256_value(stage_contract.projection(spec)),
                    "planned_public_spec_sha256": ship_common.sha256_value(stage_contract.projection(planned)),
                    "database_components": ["staging-runtime", "staging-owner"], "secret_url_slots": 3,
                    "protected_stage_eligible": False, "provider_writes": 0,
                    "outstanding": ["pitr-source-and-time-evidence", "reviewed-stage-target-handoff",
                                    "journaled-update-and-recovery", "protected-stage-and-crm-13"]}
            if pitr:
                plan["pitr"] = pitr
                plan["outstanding"].remove("pitr-source-and-time-evidence")
                plan["handoff"] = {"team_sha256": team_hash, "app_id_sha256": digest(app_id),
                    "current_deployment_sha256": digest(observation[0]), "vpc_id_sha256": digest(self.target["vpc_id"]),
                    "postgres_id_sha256": digest(restored_id), "postgres_name_sha256": digest(restored_name),
                    "retained_postgres_id_sha256": digest(source_id), "valkey_id_sha256": digest(self.target["valkey_id"]),
                    "proposed_stage_target_verified": bool(target_hashes), **target_hashes}
            binding = None
            if target_hashes:
                require(isinstance(observation[2], str) and observation[2], "restore-app-update-time")
                binding = {"plan": copy.deepcopy(plan), "source_spec": observation[1],
                           "source_updated": digest(observation[2]), "target_spec": stage_contract.spec_fingerprint(planned),
                           "owner_state": ship_common.sha256_value(state)}
                plan["review_sha256"] = ship_common.sha256_value(binding)
                require((source_endpoint, restored_endpoint) == (self.postgres_endpoint(source_id, private=True),
                        self.postgres_endpoint(restored_id, private=True)), "restore-endpoint-changed")
                plan["protected_preflight"] = stage_restore_contract.fingerprints(binding, observation[2], source_endpoint, restored_endpoint)
                plan["protected_preflight_sha256"] = ship_common.sha256_value(plan["protected_preflight"])
            return plan, binding, planned
        except ship_common.ReleaseError as exc:
            raise Refused(exc.code) from None

    def app(self, redeploy=False):
        require(self.state and self.state.get("database_verified"), "database-not-verified")
        require(self.state["images"] == self.images, "staging-image-change-requires-review")
        require(self.state["product"]["sha"] == self.latest.sha, "latest-release-changed-rerun-db-proof")
        require(self.state["product"]["images"] == self.latest.images, "private-product-images-drift")
        spec = self.build_spec()
        if redeploy:
            app_id = self.state.get("app_id")
            require(canonical_uuid(app_id), "staging-app-missing")
            before = one(self.runner.do(self.config, "apps", "get", app_id))
            require(before.get("id") == app_id and before.get("spec", {}).get("name") == "rereply-stage", "staging-app-identity")
            # The sole accepted non-secret change is the newly provisioned tenant gate.
            old = copy.deepcopy(spec)
            prior = self.state.get("applied_canary_organization")
            for component in old["services"] + old["jobs"]:
                for env in component.get("envs", []):
                    if env["key"] == "WHATOMATE_LEGACY_WHATSAPP_REPLY__ENABLED": env["value"] = "true" if prior else "false"
                    if env["key"] == "WHATOMATE_LEGACY_WHATSAPP_REPLY__ALLOWED_ORGANIZATION_IDS": env["value"] = prior or ""
            self.verify_spec(before["spec"], old)
            active_before = before.get("active_deployment") or {}
            require(canonical_uuid(active_before.get("id")) and active_before.get("phase") == "ACTIVE", "staging-active-deployment")
            active_before_id = active_before["id"]
            active_before = one(self.runner.do(self.config, "apps", "get-deployment", app_id, active_before_id))
            require(active_before.get("id") == active_before_id and active_before.get("phase") == "ACTIVE", "active-deployment-identity")
            self.verify_spec(active_before.get("spec", {}), old)
            require(before["spec"].get("vpc") == spec["vpc"] and not any(before.get(key) for key in
                    ("pending_deployment", "in_progress_deployment", "pinned_deployment")), "staging-app-drift")
            previous_deployment = before.get("active_deployment", {}).get("id")
        else:
            require(not self.apps and not self.state.get("app_id"), "staging-app-already-exists")
            previous_deployment = None
        for key in ("postgres_id", "valkey_id"):
            self.firewall(self.target[key])
        self.checkpoint("redeploy" if redeploy else "create-app")
        command = ["apps", "update", app_id] if redeploy else ["apps", "create"]
        app = one(self.runner.do(self.config, *command, "--spec", "-", input=json.dumps(spec).encode()))
        app_id = app.get("id")
        require(canonical_uuid(app_id) and (not redeploy or app_id == self.state["app_id"]), "created-app-identity")
        self.state["app_id"] = app_id
        save_private(self.state_path, self.state)
        deployment_id = None
        for key in ("pending_deployment", "in_progress_deployment", "active_deployment"):
            candidate = (app.get(key) or {}).get("id")
            if candidate and candidate != previous_deployment:
                require(canonical_uuid(candidate) and (deployment_id is None or deployment_id == candidate), "deployment-response-ambiguous")
                deployment_id = candidate
        require(deployment_id is not None, "deployment-response-ambiguous")
        self.state["deployment_id"] = deployment_id
        save_private(self.state_path, self.state)
        # Admission is additive until every health check passes, then replacement
        # is one nonempty request per cluster. A failure never empties either list.
        for key in ("postgres_id", "valkey_id"):
            rules = self.firewall(self.target[key])
            if not any(rule["type"] == "app" and rule["value"] == app_id for rule in rules):
                joined = sorted({f'{rule["type"]}:{rule["value"]}' for rule in rules} | {"app:" + app_id})
                self.runner.do(self.config, "databases", "firewalls", "replace", self.target[key], "--rule", ",".join(joined))
        for _ in range(120):
            app = one(self.runner.do(self.config, "apps", "get", app_id))
            active = app.get("active_deployment", {}) or {}
            pending = app.get("in_progress_deployment") or app.get("pending_deployment") or {}
            require(not app.get("pinned_deployment"), "staging-deployment-pinned")
            require(not pending or pending.get("id") == deployment_id, "staging-competing-deployment")
            require(pending.get("phase") not in {"ERROR", "CANCELED"}, "staging-deployment-failed")
            if active.get("phase") == "ACTIVE" and active.get("id") == deployment_id and not pending:
                break
            time.sleep(10)
        else:
            raise Refused("staging-deployment-timeout")
        self.verify_spec(app["spec"], spec)
        deployment = one(self.runner.do(self.config, "apps", "get-deployment", app_id, active["id"]))
        require(deployment.get("id") == deployment_id, "active-deployment-identity")
        self.verify_spec(deployment.get("spec", {}), spec)
        require(deployment.get("phase") == "ACTIVE" and do_app.migration_succeeded(
            deployment, job_name="rereply-rls-migrate", web_digest=self.latest.images["web"]), "predeploy-not-proven")
        origin = app.get("default_ingress", "").rstrip("/")
        parsed = urllib.parse.urlsplit(origin)
        require(parsed.scheme == "https" and parsed.hostname and parsed.hostname.endswith(".ondigitalocean.app") and
                not parsed.path and not parsed.query and not parsed.fragment and not parsed.username, "staging-origin")
        require(digest(origin) != self.production["default_ingress_sha256"], "production-origin")
        self.runner.health(origin)
        for key in ("postgres_id", "valkey_id"):
            self.runner.do(self.config, "databases", "firewalls", "replace", self.target[key], "--rule", "app:" + app_id)
            rules = self.firewall(self.target[key])
            require([(rule["type"], rule["value"]) for rule in rules] == [("app", app_id)], "trusted-sources-readback")
        self.state["origin_sha256"] = digest(origin)
        self.state["canary"].update(origin=origin, stub_origin=origin + "/_stub")
        self.state["applied_canary_organization"] = self.state["canary"].get("klinik_organization_id")
        self.completed()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("normalize-config", "db", "app", "redeploy", "restore-switch"))
    parser.add_argument("--doctl-config", type=Path, default=Path.home() / "rereply-staging/doctl.yaml")
    parser.add_argument("--team-sha256")
    parser.add_argument("--target", type=Path)
    parser.add_argument("--images", type=Path)
    parser.add_argument("--private-file", type=Path)
    parser.add_argument("--operator-ip")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--plan", action="store_true", help="observe the proposed restore switch")
    operation.add_argument("--prepare-reviewed", metavar="REVIEW_SHA256", help="reserve the private restore review")
    operation.add_argument("--submit-reviewed", metavar="REVIEW_SHA256", help="submit the approved staging switch once")
    operation.add_argument("--reconcile-reviewed", metavar="REVIEW_SHA256", help="observe that switch and its provider response")
    operation.add_argument("--close-original-reviewed", metavar="REVIEW_SHA256",
                           help="close the local journal after the original ordinary staging target is restored")
    parser.add_argument("--owner-components", action="store_true", help="plan the two staged commands using the owner profile")
    parser.add_argument("--component-proposal-sha256")
    parser.add_argument("--exclusive-maintenance-window", action="store_true")
    parser.add_argument("--observed-stage-target", type=Path,
                        help="verify the existing acknowledged private stage target during reconciliation or closeout")
    parser.add_argument("--compare-synthetic-contact", nargs=3, metavar=("BASELINE", "BASELINE_SHA256", "RESTORED"),
                        help="compare the original and restored synthetic contact observations during target verification")
    parser.add_argument("--write-stage-target", type=Path,
                        help="save the acknowledged ordinary staging target to a new private file")
    parser.add_argument("--restored-postgres-id")
    parser.add_argument("--fork-har", type=Path)
    parser.add_argument("--fork-har-sha256")
    parser.add_argument("--drill-started-at")
    parser.add_argument("--proposed-stage-target", type=Path)
    parser.add_argument("--component-preflight-receipt", type=Path,
                        help="propose component commands from a matching completed protected preflight")
    parser.add_argument("--component-preflight-receipt-sha256",
                        help="independently authenticated canonical digest of that protected receipt")
    args = parser.parse_args(argv)
    try:
        audit = (args.fork_har, args.fork_har_sha256, args.drill_started_at)
        require(all(v is None for v in audit) or (args.command == "restore-switch" and all(audit)),
                "restore-audit-arguments")
        require(not args.proposed_stage_target or all(audit), "restore-audit-arguments")
        component_preflight = (args.component_preflight_receipt, args.component_preflight_receipt_sha256)
        reviewed = args.prepare_reviewed or args.submit_reviewed or args.reconcile_reviewed or args.close_original_reviewed
        require(not args.observed_stage_target or (not args.write_stage_target and
                (args.close_original_reviewed or args.reconcile_reviewed)), "restore-owner-component-arguments")
        require(not args.compare_synthetic_contact or (args.reconcile_reviewed and args.observed_stage_target),
                "restore-contact-arguments")
        require(not args.write_stage_target or args.reconcile_reviewed, "restore-owner-component-arguments")
        require(not args.owner_components or (args.command == "restore-switch" and args.plan
                and args.proposed_stage_target and not any(component_preflight)), "restore-owner-component-arguments")
        require(not reviewed or (args.command == "restore-switch" and not any(component_preflight)
                and bool(args.proposed_stage_target) == bool(args.prepare_reviewed or args.submit_reviewed)), "restore-owner-component-arguments")
        require(bool(args.submit_reviewed) == bool(args.component_proposal_sha256)
                and bool(args.submit_reviewed or args.close_original_reviewed) == args.exclusive_maintenance_window,
                "restore-owner-component-arguments")
        require(all(value is None for value in component_preflight) or
                (args.command == "restore-switch" and args.plan and args.proposed_stage_target and all(component_preflight)),
                "restore-component-preflight-arguments")
        if args.command == "restore-switch":
            require((args.plan or reviewed) and args.restored_postgres_id and args.team_sha256 and args.target and
                    args.images and args.private_file and not args.operator_ip, "restore-plan-arguments")
        else:
            require(not args.plan and args.restored_postgres_id is None, "unexpected-restore-arguments")
        if args.command == "normalize-config":
            require(not any((args.target, args.images, args.private_file, args.operator_ip)), "normalization-arguments")
            normalize_doctl_config(args.doctl_config, args.team_sha256, Runner())
            print("staging-config: normalized")
            return 0
        require(args.target and args.images and args.private_file and (args.command == "restore-switch" or
                args.team_sha256 is None), "setup-arguments")
        state = private_path(args.private_file)
        setup = Setup(Runner(), private_path(args.doctl_config), object_json(args.target.read_bytes()), object_json(args.images.read_bytes()), state)
        if args.command == "restore-switch":
            if reviewed:
                import restore_switch
                switch = restore_switch.Switch(setup, args.team_sha256, args.restored_postgres_id, reviewed)
                options = dict(fork_audit=audit, proposed_stage_target=args.proposed_stage_target)
                if args.prepare_reviewed:
                    result = switch.prepare(**options)
                elif args.submit_reviewed:
                    result = switch.submit_owner_component(None, None, args.component_proposal_sha256,
                        maintenance_window=args.exclusive_maintenance_window, **options)
                elif args.close_original_reviewed:
                    require(not any(audit), "restore-owner-component-arguments")
                    result = switch.close_original(maintenance_window=args.exclusive_maintenance_window,
                                                   observed_stage_target=args.observed_stage_target)
                else:
                    require(not any(audit), "restore-owner-component-arguments")
                    result = switch.reconcile()
                    stage_target = args.write_stage_target or args.observed_stage_target
                    if stage_target:
                        if "ordinary_stage_restore" not in result:
                            print(json.dumps(switch.report(result["status"]), sort_keys=True))
                            raise Refused("restore-target-not-acknowledged")
                        dest = private_path(stage_target, setup.runner.root)
                        require(dest.parent == state.parent, "restore-target-private-directory")
                        original = dict(setup.state)
                        require(original.pop("pending_operation", None) == switch.marker
                                and ship_common.sha256_value(original) == switch.read(switch.journal)["owner_state"],
                                "restore-owner-target-changed")
                        source = stage_fixture.export_target(original, setup.staging_pins, setup.production, setup.template)
                        handoff = result["ordinary_stage_restore"]
                        require(ship_common.sha256_value(source) == handoff["fingerprints"]["original_target_sha256"],
                                "restore-owner-target-changed")
                        envelope = {"schema_version": 1, "profile": "staging-restore",
                                    "source_target": source, "restore": handoff}
                        if args.write_stage_target:
                            stage_fixture.publish_private(dest, envelope)
                            result["private_stage_target_written"] = True
                        else:
                            require(read_restore_input(dest, 2 * 1024 * 1024, setup.runner) ==
                                    ship_common.canonical_file_bytes(envelope), "restore-stage-target-mismatch")
                            result["private_stage_target_verified"] = True
                            if args.compare_synthetic_contact:
                                result["restored_contact"] = switch.compare_contact(handoff, *args.compare_synthetic_contact)
                print(json.dumps(result, sort_keys=True))
                return 0 if result["status"] in ("prepared", "response-recorded", "acknowledged-exact-target-active",
                                                "closed-on-original-target") else 2
            print(json.dumps(setup.restore_plan(args.team_sha256, args.restored_postgres_id,
                         fork_audit=audit if args.fork_har else None, proposed_stage_target=args.proposed_stage_target,
                         component_preflight=component_preflight if args.component_preflight_receipt else None,
                         owner_components=args.owner_components), sort_keys=True))
            return 0
        setup.preflight()
        setup.verify_images()
        if args.command == "db":
            setup.db(args.operator_ip)
        else:
            setup.app(args.command == "redeploy")
        app_fingerprint = None
        if args.command in {"app", "redeploy"}:
            require(canonical_uuid(setup.state.get("app_id")), "completed-app-identity")
            app_fingerprint = digest(setup.state["app_id"])
        print("staging-setup: complete")
        print("team_sha256=" + setup.target["team_sha256"])
        if app_fingerprint:
            print("app_id_sha256=" + app_fingerprint)
        if setup.state.get("origin_sha256"):
            print("origin_sha256=" + setup.state["origin_sha256"])
        return 0
    except Refused as exc:
        print("staging-setup: refused: " + str(exc), file=sys.stderr)
    except Exception:
        print("staging-setup: refused: unexpected-failure; inspect private journal, do not retry a pending write", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.modules["setup"] = sys.modules[__name__]
    sys.exit(main())
