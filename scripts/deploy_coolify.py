#!/usr/bin/env python3
"""Deploy one T3OS environment on Coolify to a release tag.

Used by .github/workflows/deploy.yml for staging, then production.
Order per environment: assert service identity, database backup to
Azure Blob with SHA-256 download-back verification, save current
compose, switch backend/frontend image tags, restart, verify
containers/Alembic/health/login/logs. Any failure before the switch
leaves the environment untouched. Verification failure after the
switch does NOT roll back: the new image may already have applied DB
migrations the previous image cannot locate, so restoring the old
compose alone crash-loops migrate (staging t3.9, 2026-12-14). The new
version is left running and the verified backup path is reported for
a manual decision (roll forward, or restore backup + old compose
together). The database backup is never restored automatically.

Secrets arrive only via environment variables and are never printed.
The Azure upload uses a short-lived, write-only, single-blob user
delegation SAS minted in the workflow via OIDC; it is split across
Coolify scheduled-task commands (255 char limit), the tasks are
deleted afterwards, and the SAS expires within the hour.
"""

import argparse
import ast
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.response import addinfourl

TAG_RE = re.compile(r"^v[0-9][A-Za-z0-9._-]*-t3\.[0-9]+$")
IMAGE_RE = re.compile(
    r"(?P<indent>^[ \t]*)image:[ \t]*[\"']?"
    r"ghcr\.io/(?:t3grp|vstorm-co)/agenticos-(?P<kind>backend|frontend)"
    r":(?P<old>[A-Za-z0-9._-]+?)(?P<bridge>-whatsapp-bridge)?"
    r"(?:@sha256:[0-9a-f]+)?[\"']?[ \t]*$",
    re.MULTILINE,
)


# Rootless pg_dump bootstrap for API images built before the Dockerfile
# shipped postgresql-client: the container runs as non-root, so apt
# cannot install into system paths. Redirect apt state/cache/sources
# and a copy of the dpkg status under /tmp (the status copy also moves
# the dpkg frontend lock and limits downloads to missing deps), fetch
# postgresql-client-17 download-only, extract the .debs, and expose a
# /tmp/pg/pg_dump wrapper with LD_LIBRARY_PATH. Newer images already
# have pg_dump and skip all of this.
PG_DUMP_SETUP = """set -e
command -v pg_dump >/dev/null && exit 0
B=/tmp/pg
rm -rf $B
mkdir -p $B/state/lists/partial $B/cache/archives/partial $B/root
cp /var/lib/dpkg/status $B/state/status
. /etc/os-release
printf 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian %s main\\n' "$VERSION_CODENAME" > $B/sources.list
A="apt-get -o Dir::State=$B/state -o Dir::State::status=$B/state/status -o Dir::Cache=$B/cache -o Dir::Etc::sourcelist=$B/sources.list -o Dir::Etc::sourceparts=- -o APT::Sandbox::User=root -o Acquire::Languages=none -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache="
$A update -qq
$A install -y -qq --download-only --no-install-recommends postgresql-client-17
for d in $B/cache/archives/*.deb; do dpkg-deb -x "$d" $B/root; done
T=$(uname -m)-linux-gnu
printf '#!/bin/sh\\nexec env LD_LIBRARY_PATH=%s/root/usr/lib/%s:%s/root/lib/%s %s/root/usr/lib/postgresql/17/bin/pg_dump "$@"\\n' $B $T $B $T $B > $B/pg_dump
chmod +x $B/pg_dump
$B/pg_dump --version
"""


def log(message: str) -> None:
    print(f"[deploy] {message}", flush=True)


def redact(text: str) -> str:
    """Strip SAS/query-string secrets from task output before logging."""
    text = re.sub(r"\?[A-Za-z0-9_=&%+./~-]{20,}", "?<redacted>", text)
    return re.sub(r"\b(sig|se|st|sp|spr|sv|sr)=[^&\s'\"]+", r"\1=<redacted>", text)


def fail(message: str) -> SystemExit:
    return SystemExit(f"[deploy] ERROR: {message}")


class _HttpRequestShape(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    """Set the method and headers on the opener's Request, first hop only."""

    def __init__(self, method: str, headers: dict[str, str]) -> None:
        super().__init__()
        self._method = method
        self._headers = headers
        self._applied = False

    def http_request(self, request: urllib.request.Request) -> urllib.request.Request:
        return self._shape(request)

    def https_request(self, request: urllib.request.Request) -> urllib.request.Request:
        return self._shape(request)

    def _shape(self, request: urllib.request.Request) -> urllib.request.Request:
        if not self._applied:
            self._applied = True
            request.method = self._method
            for name, value in self._headers.items():
                request.add_header(name, value)
        return super().do_request_(request)


def _open_http(
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 60,
) -> addinfourl:
    """Open an http(s) URL; no other scheme can be opened through here."""
    scheme = urlsplit(url).scheme
    if scheme not in {"http", "https"}:
        raise fail(f"refusing URL with scheme {scheme!r}; only http/https")
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.ProxyHandler())
    opener.add_handler(_HttpRequestShape(method, headers or {}))
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPRedirectHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.UnknownHandler())
    return opener.open(url, data=data, timeout=timeout)


class Coolify:
    def __init__(self, base_url: str, token: str, service_uuid: str) -> None:
        self.base = base_url.rstrip("/")
        self.token = token
        self.uuid = service_uuid

    def call(self, method: str, path: str, body: dict | None = None) -> object:
        try:
            with _open_http(
                f"{self.base}{path}",
                method=method,
                data=json.dumps(body).encode() if body is not None else None,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                timeout=60,
            ) as response:
                raw = response.read().decode()
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            raise fail(f"Coolify {method} {path} -> HTTP {error.code}: {detail}") from None
        except urllib.error.URLError as error:
            raise fail(f"Coolify {method} {path} unreachable: {error.reason}") from None
        return json.loads(raw) if raw.strip() else {}

    def service(self) -> dict:
        result = self.call("GET", f"/services/{self.uuid}")
        if not isinstance(result, dict):
            raise fail("Coolify service response was not an object")
        return result

    def run_task(self, name: str, container: str, command: str, timeout: int = 900) -> str:
        """Run one command in a container via a one-off scheduled task.

        Returns the execution message (command output) when Coolify
        exposes it; raises on failure or timeout. The task is always
        deleted afterwards.
        """
        if len(command) > 255:
            raise fail(f"scheduled-task command over 255 chars ({len(command)})")
        created = self.call(
            "POST",
            f"/services/{self.uuid}/scheduled-tasks",
            {
                "name": name,
                "command": command,
                "frequency": "* * * * *",
                "container": container,
                "timeout": timeout,
                "enabled": True,
            },
        )
        task_uuid = created.get("uuid") if isinstance(created, dict) else None
        if not task_uuid:
            raise fail("Coolify did not return a scheduled-task uuid")
        try:
            deadline = time.monotonic() + timeout + 180
            seen: list[str] = []
            disabled = False
            while time.monotonic() < deadline:
                executions = self.call(
                    "GET", f"/services/{self.uuid}/scheduled-tasks/{task_uuid}/executions"
                )
                if isinstance(executions, list) and executions:
                    if not disabled:
                        # First execution exists: disable the cron so a
                        # task running over a minute is not refired
                        # concurrently (duplicate dump/upload executions
                        # mutating /tmp/d caused the Deploy #23 backup
                        # SHA mismatch). Best-effort: deletion in the
                        # finally block remains the hard cleanup.
                        disabled = True
                        try:
                            self.call(
                                "PATCH",
                                f"/services/{self.uuid}/scheduled-tasks/{task_uuid}",
                                {"enabled": False},
                            )
                        except SystemExit:
                            log(
                                f"WARNING: could not disable scheduled task {name} after first execution"
                            )
                    # The cron refires every minute, so several executions
                    # can exist and list order is not guaranteed; a single
                    # running row must not mask a finished one.
                    rows = [e for e in executions if isinstance(e, dict)]
                    seen = [str(e.get("status", "?")).lower() for e in rows]
                    for row in rows:
                        if str(row.get("status", "")).lower() == "success":
                            return str(row.get("message") or "")
                    if rows and all(
                        str(e.get("status", "")).lower() in {"failed", "failure", "error"}
                        for e in rows
                    ):
                        detail = redact(str(rows[0].get("message") or ""))[-2000:]
                        raise fail(
                            f"scheduled task {name} failed in {container}"
                            + (f": {detail}" if detail else "")
                        )
                time.sleep(15)
            raise fail(
                f"scheduled task {name} did not finish in time "
                f"(execution statuses: {seen or 'none reported'})"
            )
        finally:
            try:
                self.call("DELETE", f"/services/{self.uuid}/scheduled-tasks/{task_uuid}")
                tasks = self.call("GET", f"/services/{self.uuid}/scheduled-tasks")
                if not isinstance(tasks, list) or any(
                    not isinstance(task, dict) or not isinstance(task.get("uuid"), str)
                    for task in tasks
                ):
                    raise fail(f"could not verify deletion of scheduled task {name}")
                if any(task["uuid"] == task_uuid for task in tasks):
                    raise fail(f"scheduled task {name} still exists after deletion")
            except SystemExit as error:
                raise fail(
                    f"scheduled task {name} cleanup failed ({error}); remove it manually"
                ) from None


def rewrite_compose(compose: str, tag: str) -> tuple[str, list[str]]:
    """Point backend/frontend images at tag; return (compose, old images)."""
    old_images: list[str] = []

    def replace(match: re.Match) -> str:
        old_images.append(match.group(0).strip())
        bridge = match.group("bridge") or ""
        return (
            f"{match.group('indent')}image: "
            f"ghcr.io/t3grp/agenticos-{match.group('kind')}:{tag}{bridge}"
        )

    updated = IMAGE_RE.sub(replace, compose)
    if not old_images:
        raise fail("no backend/frontend image lines found in compose; refusing to switch")
    # Add pull_policy: missing under each rewritten image line unless the
    # same service block already sets pull_policy.
    lines = updated.splitlines()
    out: list[str] = []
    for index, line in enumerate(lines):
        out.append(line)
        if IMAGE_RE.match(line):
            indent = line[: len(line) - len(line.lstrip())]
            block_has_policy = False
            for following in lines[index + 1 :]:
                if following.strip() and len(following) - len(following.lstrip()) < len(indent):
                    break
                if following.strip().startswith("pull_policy:"):
                    block_has_policy = True
                    break
            if not block_has_policy:
                out.append(f"{indent}pull_policy: missing")
    return "\n".join(out) + "\n", old_images


# Scheduled tasks exec into a compose service by name, and service names
# differ per environment (staging: agenticos-api/agenticos-db, the
# production compose: app/db). Hardcoding the staging name failed
# production pre-backup with "No valid container was found" (Deploy
# #16), so both names are discovered from the fetched compose.
SERVICE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
NON_API_MARKERS = (
    "migrate",
    "worker",
    "wa-",
    "whatsapp",
    "keeper",
    "subscription",
    "sandbox",
    "rehearse",
    "backup",
    "browser",
    "visual",
)


def normalize_compose(compose: str) -> str:
    """Undo transport escaping if the API returned compose escaped.

    Coolify normally returns plain YAML (image lines matched in
    Deploy #17/#18 prove newlines are real), but tolerate a
    JSON-escaped (literal \\n) or quoted representation so discovery
    never silently sees one giant line.
    """
    text = compose.strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            decoded = json.loads(text)
            if isinstance(decoded, str):
                text = decoded
        except ValueError:
            pass
    if "\\n" in text and text.count("\n") < 3:
        text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    return text


def parse_compose_services(compose: str) -> dict[str, str]:
    """Map compose service name -> its block text (no YAML dependency).

    Tolerates the shapes Coolify round-trips: any indentation, quoted
    or unquoted keys/values, inline comments, column-0 comments inside
    the services mapping (hand-edited staging compose, Deploy #17),
    and flow-style service values. Falls back to treating top-level
    keys as services when there is no services: wrapper.
    """
    lines = normalize_compose(compose).expandtabs(8).splitlines()
    # Locate the services: key at any indent; remember its indent so
    # only keys at the first child indent count as service names.
    services_at = None
    services_indent = 0
    for i, line in enumerate(lines):
        match = re.match(r"^(\s*)[\"']?services[\"']?\s*:\s*(#.*)?$", line)
        if match:
            services_at, services_indent = i, len(match.group(1))
            break
    body = lines[services_at + 1 :] if services_at is not None else lines
    base_indent = services_indent if services_at is not None else -1

    services: dict[str, str] = {}
    service_indent: int | None = None
    current: str | None = None
    key_re = re.compile(r"^(\s*)[\"']?([A-Za-z0-9][A-Za-z0-9_.-]*)[\"']?\s*:(?:\s+(.*))?$")
    for line in body:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue  # comments/blanks never end the mapping
        indent = len(line) - len(line.lstrip())
        if service_indent is not None and indent <= base_indent:
            break  # dedent to/below services: -> next top-level key
        match = key_re.match(line)
        if match and (service_indent is None or indent == service_indent):
            if service_indent is None:
                if indent <= base_indent:
                    continue  # stray key above service level
                service_indent = indent
            current = match.group(2)
            # Flow-style value (name: {image: ...}) is part of block.
            services[current] = (match.group(3) or "") + "\n"
            continue
        if current is not None:
            services[current] += line + "\n"
    return services


def _service_image(block: str) -> str:
    match = re.search(
        r"(?:^|[\s{,])image\s*:\s*[\"']?([^\"\'\s#,]+)",
        block,
        re.MULTILINE,
    )
    return match.group(1).rstrip("}") if match else ""


def discover_api_container(compose: str) -> str:
    """API service name: backend image, not a sidecar, serving HTTP."""
    services = parse_compose_services(compose)
    log(
        f"compose discovery: {len(compose)} chars, "
        f"{compose.count(chr(10))} newlines, services={sorted(services)}"
    )
    scored: list[tuple[int, str]] = []
    for name, block in services.items():
        image = _service_image(block)
        if (
            "agenticos-backend" not in image
            and not image.endswith("-backend")
            and "-backend:" not in image
            and "-backend}" not in image
        ):
            continue
        if "whatsapp-bridge" in image:
            continue
        lowered = name.lower()
        command = " ".join(
            line.split(":", 1)[1]
            for line in block.splitlines()
            if re.match(r"^\s*(command|entrypoint):", line)
        ).lower()
        # Name markers exclude sidecars. Command markers must be
        # specific: the API command itself is
        # "uvicorn ... --workers 2 --timeout-worker-healthcheck 60",
        # so a bare "worker" substring excluded the API service and
        # discovery found nothing (Deploy #17/#18, staging compose
        # itself is bog-standard).
        if any(marker in lowered for marker in NON_API_MARKERS):
            continue
        if re.search(
            r"db\s+upgrade|alembic\s+upgrade|app\.worker|"
            r"celery\b[^|;&]*\bworker\b|whatsapp|keeper|subscription|"
            r"sandbox|rehearse|backup|browser|visual",
            command,
        ):
            continue
        score = 0
        if lowered in ("agenticos-api", "api", "app", "backend"):
            score += 40
        elif "api" in lowered:
            score += 30
        if "uvicorn" in block or "gunicorn" in block:
            score += 50
        if "/api/v1/health" in block:
            score += 30
        if "loadbalancer.server.port=8000" in block or ":8000" in block:
            score += 10
        scored.append((score, name))
    if not scored:
        raise fail("no API service (backend image) found in compose; refusing to deploy")
    scored.sort(reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        raise fail(
            f"ambiguous API service in compose ({[name for _, name in scored]}); refusing to guess"
        )
    name = scored[0][1]
    if not SERVICE_NAME_RE.match(name):
        raise fail(f"discovered API service name {name!r} is not shell-safe")
    return name


def discover_db_host(compose: str) -> str:
    """Database service name, for the POSTGRES_HOST fallback in pg_dump."""
    for name, block in parse_compose_services(compose).items():
        image = _service_image(block)
        if (
            "pgvector" in image or re.search(r"(^|/)postgres[:@]", image)
        ) and SERVICE_NAME_RE.match(name):
            return name
    for fallback in ("agenticos-db", "db", "postgres"):
        if fallback in parse_compose_services(compose):
            return fallback
    return "agenticos-db"


class _UploadMismatch(Exception):
    """A chunk upload landed wrong; the caller may retry it once."""


def verify_part_size(output: str, expected: int, label: str, index: int) -> None:
    """Chunk-write tasks report the part file size via wc -c."""
    sizes = re.findall(r"\b\d+\b", output)
    actual = int(sizes[-1]) if sizes else -1
    if actual != expected:
        raise _UploadMismatch(
            f"{label} chunk {index} size mismatch: expected {expected} "
            f"bytes, container reports {actual}"
        )


def _verify_assembled(output: str, expected_sha: str, label: str) -> None:
    if expected_sha not in output:
        raise _UploadMismatch(f"{label} SHA-256 mismatch after chunk upload")


def split_chunks(payload: str, budget: int = 180) -> list[str]:
    """Split so each chunk's shell-escaped form fits the budget.

    A single quote escapes to four characters, so chunking by raw
    length could push a secret chunk command past the 255-char task
    limit; chunking by escaped length cannot.
    """
    chunks: list[str] = []
    current: list[str] = []
    used = 0
    for char in payload:
        cost = 4 if char == "'" else 1
        if current and used + cost > budget:
            chunks.append("".join(current))
            current, used = [], 0
        current.append(char)
        used += cost
    if current:
        chunks.append("".join(current))
    return chunks


def chunk_write_command(chunk: str, token: str, index: int, secret: bool = False) -> str:
    """Write one chunk to its own part file, truncating, and report size.

    Part files make every chunk write idempotent: a refired cron task
    rewrites identical bytes instead of appending a duplicate or
    wiping earlier chunks (the shared append file lost chunks when a
    late `rm -f` refired mid-upload, staging deploy of v1.125.0-t3.4).
    """
    path = f"/tmp/u{token}.p{index:04d}"
    escaped = chunk.replace("'", "'\\''")
    umask = "umask 077; " if secret else ""
    return f"{umask}printf %s '{escaped}' > {path}; wc -c <{path}"


def assemble_command(token: str, target: str, secret: bool = False) -> str:
    """Concatenate part files in name order, hash the result, drop parts."""
    if secret:
        # rm first so the assembled secret never inherits loose
        # permissions from a file an earlier run left behind.
        return (
            f"umask 077; rm -f {target}; cat /tmp/u{token}.p* > {target} "
            f"&& sha256sum {target} && rm -f /tmp/u{token}.p*"
        )
    return f"cat /tmp/u{token}.p* > {target} && sha256sum {target} && rm -f /tmp/u{token}.p*"


def upload_payload(
    coolify: Coolify,
    prefix: str,
    name: str,
    container: str,
    payload: str,
    label: str,
    target: str,
    secret: bool = False,
) -> None:
    """Upload a payload into the container in small chunks.

    Each attempt uses a fresh random token for its part files, so no
    pre-upload cleanup task is needed and stale parts from an earlier
    attempt or run can never be assembled by mistake. A size or hash
    mismatch retries the whole upload once with a fresh token (covers
    a container restart mid-upload); a second mismatch fails before
    anything is switched, with the attempt's parts removed.
    """
    if not payload:
        raise fail(f"{label} payload is empty; refusing to upload")
    chunks = split_chunks(payload)
    if len(chunks) > 9999:
        raise fail(f"{label} payload needs {len(chunks)} chunks; refusing to upload")
    expected_sha = hashlib.sha256(payload.encode()).hexdigest()
    last_error: _UploadMismatch | None = None
    for attempt in (1, 2):
        token = secrets.token_hex(4)
        try:
            for index, chunk in enumerate(chunks):
                output = coolify.run_task(
                    f"{prefix}-{name}{attempt}-{index + 1}",
                    container,
                    chunk_write_command(chunk, token, index, secret),
                    timeout=300,
                )
                verify_part_size(output, len(chunk), label, index + 1)
            output = coolify.run_task(
                f"{prefix}-{name}{attempt}-assemble",
                container,
                assemble_command(token, target, secret),
                timeout=300,
            )
            _verify_assembled(output, expected_sha, label)
        except _UploadMismatch as error:
            last_error = error
            try:
                coolify.run_task(
                    f"{prefix}-{name}{attempt}-discard",
                    container,
                    f"rm -f /tmp/u{token}.p* {target}",
                    timeout=300,
                )
            except SystemExit:
                log(f"WARNING: could not remove failed {label} upload parts in container")
            if attempt == 1:
                log(f"{error}; retrying {label} upload with fresh part names")
        else:
            return
    raise fail(f"{last_error}; refusing to continue")


def run_backup_attempts(attempt, max_attempts: int = 3) -> bool:
    """Retry an upload+verify attempt; True only when verified."""
    for index in range(1, max_attempts + 1):
        if attempt(index):
            return True
        log(f"backup attempt {index}/{max_attempts} not verified")
    return False


def azure_blob_size(account: str, container: str, blob: str) -> int:
    result = subprocess.run(
        [
            "az",
            "storage",
            "blob",
            "show",
            "--account-name",
            account,
            "--container-name",
            container,
            "--name",
            blob,
            "--auth-mode",
            "login",
            "--query",
            "properties.contentLength",
            "-o",
            "tsv",
            "--only-show-errors",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return int(result.stdout.strip())


def azure_blob_download(account: str, container: str, blob: str, dest: str) -> None:
    subprocess.run(
        [
            "az",
            "storage",
            "blob",
            "download",
            "--account-name",
            account,
            "--container-name",
            container,
            "--name",
            blob,
            "--file",
            dest,
            "--auth-mode",
            "login",
            "--only-show-errors",
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def backup_database(
    coolify: Coolify,
    env_name: str,
    stamp: str,
    api_container: str,
    db_host: str,
) -> tuple[str, str]:
    account = os.environ.get("AZURE_STORAGE_ACCOUNT", "")
    container = os.environ.get("AZURE_STORAGE_CONTAINER", "")
    sas_url = os.environ.get("AZURE_BACKUP_SAS_URL", "")
    if not (account and container and sas_url):
        raise fail(
            "Azure backup is not configured (AZURE_STORAGE_ACCOUNT, "
            "AZURE_STORAGE_CONTAINER, AZURE_BACKUP_SAS_URL); refusing to "
            "switch images without a verified backup"
        )
    prefix_dir = "agenticos-demo" if env_name == "staging" else "agenticos-production"
    # The workflow mints the SAS for one exact blob and passes its name.
    blob = os.environ.get("AZURE_BACKUP_BLOB") or f"{prefix_dir}/{stamp}-predeploy.dump"
    if not blob.startswith(f"{prefix_dir}/"):
        raise fail(f"backup blob {blob!r} is outside {prefix_dir}/; refusing")
    prefix = f"deploy-{env_name}-{stamp}"
    # Dump and upload from the API container, not the database one:
    # production keeps the database on an internal network with no
    # internet route, so apt and the Blob upload cannot run there.
    # The API container is on both networks and ships Python.
    log("ensuring pg_dump exists in API container (rootless fetch if missing)")
    # Upload the setup script in chunks (255-char task limit), same
    # pattern as the SAS URL below, then run it. upload_payload
    # verifies the assembled base64 by SHA-256 before this runs it.
    encoded = base64.b64encode(PG_DUMP_SETUP.encode()).decode()
    upload_payload(
        coolify, prefix, "pg", api_container, encoded, "pg_dump setup", "/tmp/pgsetup.b64"
    )
    coolify.run_task(
        f"{prefix}-preflight",
        api_container,
        "base64 -d /tmp/pgsetup.b64 > /tmp/pgsetup.sh && "
        "sh /tmp/pgsetup.sh && rm -f /tmp/pgsetup.b64 /tmp/pgsetup.sh",
        timeout=600,
    )
    log("dumping database")
    output = coolify.run_task(
        f"{prefix}-dump",
        api_container,
        # Short form: the long form exceeded the 255-char task limit
        # with the staging db host name (Deploy #24).
        "PGPASSWORD=$POSTGRES_PASSWORD PATH=/tmp/pg:$PATH pg_dump -Fc "
        f"-h ${{POSTGRES_HOST:-{db_host}}} -p ${{POSTGRES_PORT:-5432}} "
        "-U $POSTGRES_USER -d $POSTGRES_DB "
        "-f /tmp/d.part && mv /tmp/d.part /tmp/d && "
        "sha256sum /tmp/d && wc -c </tmp/d",
        timeout=1800,
    )
    match = re.search(r"\b[0-9a-f]{64}\b", output)
    if not match:
        raise fail(
            "could not read dump SHA-256 from task output (token may lack "
            "read:sensitive); refusing to switch without verified backup"
        )
    expected_sha = match.group(0)
    sizes = re.findall(r"\b\d+\b", output[match.end() :])
    if not sizes:
        raise fail("could not read dump size from task output; refusing to switch")
    expected_size = int(sizes[-1])
    log(f"dump complete: {expected_size} bytes sha256={expected_sha}")
    log("uploading backup to Azure Blob")
    upload_payload(
        coolify,
        prefix,
        "url",
        api_container,
        sas_url,
        "backup SAS URL",
        "/tmp/u",
        secret=True,
    )

    def attempt(index: int) -> bool:
        # Re-hash the dump in-container before each upload: a mutated
        # or truncated /tmp/d must never reach the blob.
        output = coolify.run_task(
            f"{prefix}-verify{index}",
            api_container,
            "python3 -c \"import hashlib;d=open('/tmp/d','rb');"
            "h=hashlib.sha256();"
            "[h.update(c) for c in iter(lambda:d.read(1<<20),b'')];"
            'print(h.hexdigest())"',
            timeout=600,
        )
        if expected_sha not in output:
            log(f"dump file hash changed before upload attempt {index}; not uploading")
            return False
        coolify.run_task(
            f"{prefix}-upload{index}",
            api_container,
            'python3 -c "import os,urllib.request as q;'
            "f=open('/tmp/d','rb');"
            "r=q.Request(open('/tmp/u').read(),data=f,method='PUT',"
            "headers={'x-ms-blob-type':'BlockBlob',"
            "'Content-Length':str(os.path.getsize('/tmp/d'))});"
            'q.urlopen(r,timeout=900)"',
            timeout=1800,
        )
        try:
            blob_size = azure_blob_size(account, container, blob)
        except (subprocess.CalledProcessError, ValueError) as error:
            # Download-back size+SHA below is authoritative; a failed
            # size probe must not false-fail a verified backup.
            log(f"blob size probe failed on attempt {index}: {error}; verifying by download")
            blob_size = expected_size
        log(f"blob size {blob_size} bytes (expected {expected_size})")
        if blob_size != expected_size:
            return False
        log("downloading backup back to verify SHA-256")
        digest = hashlib.sha256()
        downloaded = 0
        with tempfile.TemporaryDirectory(prefix=f"{env_name}-predeploy-") as tmp_dir:
            dest = Path(tmp_dir) / "download.dump"
            try:
                azure_blob_download(account, container, blob, str(dest))
            except subprocess.CalledProcessError as error:
                log(f"backup download-back failed: {error.stderr.strip()[:300]}")
                return False
            with dest.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
                    downloaded += len(chunk)
        log(
            f"downloaded {downloaded} bytes sha256={digest.hexdigest()} "
            f"(expected {expected_size} bytes sha256={expected_sha})"
        )
        return downloaded == expected_size and digest.hexdigest() == expected_sha

    try:
        verified = run_backup_attempts(attempt)
    finally:
        try:
            coolify.run_task(
                f"{prefix}-cleanup",
                api_container,
                "rm -rf /tmp/d /tmp/d.part /tmp/u /tmp/pg",
                timeout=300,
            )
        except SystemExit:
            log("WARNING: backup temp cleanup failed; remove /tmp/d, /tmp/u and /tmp/pg manually")
    if not verified:
        raise fail("backup SHA-256 mismatch after download-back; refusing to switch")
    log(f"backup verified: {container}/{blob} sha256={expected_sha}")
    return blob, expected_sha


def poll_url(url: str, needle: str, timeout: int, label: str) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with _open_http(url, timeout=15) as response:
                body = response.read().decode(errors="replace")
                if response.status == 200 and needle.lower() in body.lower():
                    log(f"{label} OK")
                    return True
        except Exception as error:
            log(f"{label} not ready yet ({error})")
        time.sleep(15)
    log(f"{label} did not become ready within {timeout}s")
    return False


def expected_alembic_head(versions: Path | None = None) -> str:
    """Single migration head from backend/alembic/versions in checkout.

    Parse with AST, not regex: merge migrations declare down_revision as
    a tuple spanning several lines, and a line regex sees none of the
    parents, reporting every merged branch as a head (Deploy #15).
    """
    if versions is None:
        versions = Path(__file__).resolve().parent.parent / "backend/alembic/versions"
    revisions: set[str] = set()
    parents: set[str] = set()
    for path in versions.glob("*.py"):
        tree = ast.parse(path.read_text(errors="replace"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                name, value = node.target.id, node.value
            elif (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                name, value = node.targets[0].id, node.value
            else:
                continue
            if name not in ("revision", "down_revision") or value is None:
                continue
            try:
                literal = ast.literal_eval(value)
            except ValueError, SyntaxError:
                raise fail(
                    f"non-literal {name} in {path.name}; cannot compute Alembic head"
                ) from None
            if name == "revision":
                if isinstance(literal, str):
                    revisions.add(literal)
            elif isinstance(literal, str):
                parents.add(literal)
            elif isinstance(literal, (tuple, list)):
                parents.update(item for item in literal if isinstance(item, str))
    heads = revisions - parents
    if len(heads) != 1:
        raise fail(f"expected one Alembic head in checkout, found {sorted(heads)}")
    return heads.pop()


def verify(coolify: Coolify, env_name: str, tag: str, stamp: str) -> list[str]:
    problems: list[str] = []
    service = coolify.service()
    status = str(service.get("status", ""))
    log(f"service status: {status or 'unknown'}")
    if "running" not in status:
        problems.append(f"service status is {status or 'unknown'}, not running")
    compose = service.get("docker_compose_raw") or ""
    if f"agenticos-backend:{tag}" not in compose or f"agenticos-frontend:{tag}" not in compose:
        problems.append("compose does not reference the new backend/frontend tag")
    api_host = os.environ["DEPLOY_API_HOST"]
    app_host = os.environ["DEPLOY_APP_HOST"]
    if not poll_url(f"https://{api_host}/api/v1/health", "healthy", 600, "health endpoint"):
        problems.append("health endpoint not healthy")
    if not poll_url(f"https://{app_host}/login", "login", 300, "login page"):
        problems.append("login page did not load")
    try:
        # One short query, not two `alembic` invocations: each loads
        # env.py (all models + a DB transaction) and can outlive the
        # one-minute cron interval, piling up overlapping executions.
        # Expected head comes from the migration files in this checkout.
        expected = expected_alembic_head()
        api_container = discover_api_container(compose)
        output = coolify.run_task(
            f"deploy-{env_name}-{stamp}-alembic",
            api_container,
            'timeout 120 python -c "from sqlalchemy import create_engine,text;'
            "from app.core.config import settings;"
            "e=create_engine(settings.DATABASE_URL_SYNC);"
            "print(e.connect().execute(text("
            "'select version_num from alembic_version')).scalar())\"",
            timeout=300,
        )
        revisions = re.findall(r"\b[0-9a-f]{4,}_[a-z0-9_]+\b|\b[0-9a-f]{12}\b", output)
        log(f"alembic current={revisions or 'unparsed'} expected head={expected}")
        if not revisions or revisions[-1] != expected:
            problems.append(f"Alembic current {revisions or 'unreadable'} != head {expected}")
    except SystemExit as error:
        problems.append(str(error))
    check_logs(coolify, service)
    return problems


def check_logs(coolify: Coolify, service: dict) -> None:
    """Best-effort: log access needs read:sensitive; warn, never gate."""
    applications = service.get("applications") or []
    for app in applications:
        if not isinstance(app, dict) or not app.get("uuid"):
            continue
        try:
            result = coolify.call(
                "GET",
                f"/services/{coolify.uuid}/applications/{app['uuid']}/logs?lines=100",
            )
        except SystemExit:
            log("WARNING: logs unreadable with this token; check manually in Coolify")
            return
        text = json.dumps(result)
        errors = len(re.findall(r"\b(ERROR|CRITICAL|Traceback)\b", text))
        log(f"logs for {app.get('name', app['uuid'])}: {errors} error markers in last 100 lines")


def switch(coolify: Coolify, compose: str) -> None:
    encoded = base64.b64encode(compose.encode()).decode()
    coolify.call("PATCH", f"/services/{coolify.uuid}", {"docker_compose_raw": encoded})
    coolify.call("POST", f"/services/{coolify.uuid}/restart?latest=true")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", choices=["staging", "production"], required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    if not TAG_RE.match(args.tag):
        raise fail(f"tag {args.tag!r} does not match v<upstream>-t3.<n>")
    token = os.environ.get("COOLIFY_TOKEN", "")
    service_uuid = os.environ.get("COOLIFY_SERVICE_UUID", "")
    expected_name = os.environ.get("COOLIFY_EXPECTED_SERVICE_NAME", "")
    if not (token and service_uuid and expected_name):
        raise fail(
            "COOLIFY_TOKEN, COOLIFY_SERVICE_UUID and "
            "COOLIFY_EXPECTED_SERVICE_NAME must be set; refusing to deploy"
        )
    coolify = Coolify(
        os.environ.get("COOLIFY_API_URL", "https://cc.t3.group/api/v1"),
        token,
        service_uuid,
    )
    service = coolify.service()
    actual_name = str(service.get("name", ""))
    if actual_name != expected_name:
        raise fail(
            f"service identity mismatch: expected {expected_name!r}, "
            f"got {actual_name!r}; aborting before any change"
        )
    log(f"deploying {args.env} ({actual_name}) to {args.tag}")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    original_compose = service.get("docker_compose_raw") or ""
    if not original_compose:
        raise fail("service has no docker_compose_raw; refusing to switch")
    with tempfile.NamedTemporaryFile(
        mode="w", prefix=f"{args.env}-compose-rollback-", suffix=".yml", delete=False
    ) as handle:
        handle.write(original_compose)
        rollback_path = Path(handle.name)
    rollback_path.chmod(0o600)
    compose_sha = hashlib.sha256(original_compose.encode()).hexdigest()
    log(f"previous compose saved to {rollback_path} (sha256={compose_sha})")
    new_compose, old_images = rewrite_compose(original_compose, args.tag)
    log(f"previous images: {old_images}")
    # Backup tasks exec into the API container; if a prior rollback left
    # the service down, restart the current compose first and require
    # health before backing up (never switch on an unverified backup).
    if not poll_url(
        f"https://{os.environ['DEPLOY_API_HOST']}/api/v1/health",
        "healthy",
        60,
        "health endpoint before backup",
    ):
        log("service unhealthy before backup; restarting current compose")
        coolify.call("POST", f"/services/{coolify.uuid}/restart")
        if not poll_url(
            f"https://{os.environ['DEPLOY_API_HOST']}/api/v1/health",
            "healthy",
            600,
            "health endpoint after restart",
        ):
            raise fail("service still unhealthy after restart; refusing to deploy")
    api_container = discover_api_container(original_compose)
    db_host = discover_db_host(original_compose)
    log(f"API container: {api_container} (db host fallback: {db_host})")
    backup_blob, backup_sha = backup_database(coolify, args.env, stamp, api_container, db_host)
    log("switching images and restarting")
    switch(coolify, new_compose)
    problems = verify(coolify, args.env, args.tag, stamp)
    if problems:
        # Never auto-rollback after the switch: migrations from the new
        # image may already be applied, and the previous image cannot
        # locate those revisions (migrate crash-loop, service 503).
        # Leave the new version running; a human decides roll-forward
        # vs restoring the verified backup together with old compose.
        container = os.environ.get("AZURE_STORAGE_CONTAINER", "")
        raise fail(
            f"{args.env} verification failed for {args.tag}: {problems}. "
            f"NOT rolled back (DB may already be migrated); new version "
            f"left running for manual decision. Previous images: "
            f"{old_images}. Verified pre-deploy backup: "
            f"{container}/{backup_blob} sha256={backup_sha}."
        )
    log(f"{args.env} deployed to {args.tag} and verified")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a") as handle:
            handle.write(
                f"### {args.env} deployed to `{args.tag}`\n"
                f"- service: {actual_name}\n"
                f"- previous images: {old_images}\n"
                f"- previous compose sha256: `{compose_sha}`\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
