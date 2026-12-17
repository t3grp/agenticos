"""Curated package catalog, integrity, disclosure scan and ZIP export.

Phase 1 is T3-curated: packages are authored in the repository under
`app/core/catalog/marketplace/<slug>/package.yaml` (app bodies may live in
sibling files referenced as `body_file`). The same manifest shape is what
export writes and install reads, so open publishing later only changes how a
listing is admitted, not the format.
"""

import hashlib
import io
import json
import re
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.schemas.marketplace import ExportPreview, PackageManifest

CATALOG_DIR = Path(__file__).resolve().parents[2] / "core" / "catalog" / "marketplace"

_UUID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)
_URL = re.compile(r"https?://[^\s\"'<>)\]]+")
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b")),
    ("bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("password assignment", re.compile(r"(?i)\bpassword\s*[:=]\s*\S+")),
    (
        "secret assignment",
        re.compile(r"(?i)\b(?:api[_-]?key|secret|token)\s*[:=]\s*['\"][^'\"]{8,}['\"]"),
    ),
)
_IDENTITY_KEYS = frozenset(
    {
        "owner_user_id",
        "creator_user_id",
        "created_by",
        "organization_id",
        "member_ids",
        "group_ids",
        "user_ids",
        "connection_id",
        "secret_id",
        "public_key",
        "password_hash",
        "webhook_secret",
        "error_workflow_run_as",
        "run_as_user_id",
        "approver_user_id",
        "record_grants",
        "external_id",
    }
)


def canonical_manifest(manifest: PackageManifest) -> bytes:
    payload = manifest.model_dump(mode="json", exclude_none=True)
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def manifest_sha256(manifest: PackageManifest) -> str:
    return hashlib.sha256(canonical_manifest(manifest)).hexdigest()


def manifest_snapshot(manifest: PackageManifest) -> str:
    """The manifest as installed, kept on the receipt for update diffs.

    Repository seed packages only carry their current version, so without
    this an install from a superseded seed version has no baseline to diff
    an update against.
    """
    return canonical_manifest(manifest).decode()


def manifest_from_snapshot(snapshot: str | None) -> PackageManifest | None:
    if not snapshot:
        return None
    try:
        return PackageManifest.model_validate(json.loads(snapshot))
    except ValueError:
        return None


def _load_package(path: Path) -> PackageManifest:
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"{path} is not a package manifest")
    for resource in raw.get("resources", []):
        if isinstance(resource, dict) and "body_file" in resource:
            body_path = (path.parent / str(resource.pop("body_file"))).resolve()
            if path.parent.resolve() not in body_path.parents:
                raise ValueError(f"{path} body_file escapes the package directory")
            resource["body"] = body_path.read_text(encoding="utf-8")
    return PackageManifest.model_validate(raw)


@lru_cache(maxsize=1)
def catalog_packages() -> tuple[PackageManifest, ...]:
    if not CATALOG_DIR.exists():
        return ()
    packages = [_load_package(path) for path in sorted(CATALOG_DIR.glob("*/package.yaml"))]
    ids = [package.package.id for package in packages]
    if len(ids) != len(set(ids)):
        raise ValueError("Curated marketplace package ids must be distinct")
    return tuple(packages)


def get_package(package_id: str) -> PackageManifest | None:
    for package in catalog_packages():
        if package.package.id == package_id:
            return package
    return None


def _walk(value: Any, location: str, out: list[tuple[str, str]]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _walk(item, f"{location}.{key}", out)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk(item, f"{location}[{index}]", out)
    elif isinstance(value, str) and value:
        out.append((location, value))


def free_text_fields(manifest: PackageManifest) -> list[tuple[str, str]]:
    """Every authored string in the package, by location, for disclosure."""
    out: list[tuple[str, str]] = []
    _walk(manifest.model_dump(mode="json", exclude_none=True), "manifest", out)
    return out


def scrub_findings(manifest: PackageManifest) -> list[str]:
    """Schema scrub gate: identity/authority keys and source UUIDs refuse.

    Curated manifests are authored with logical keys, so any UUID-shaped
    string or identity field is a leak from a source workspace, not content.
    """
    findings: list[str] = []
    payload = manifest.model_dump(mode="json", exclude_none=True)

    def visit(value: Any, location: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in _IDENTITY_KEYS:
                    findings.append(f"{location}.{key}: identity/authority field")
                visit(item, f"{location}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{location}[{index}]")
        elif isinstance(value, str) and _UUID.search(value):
            findings.append(f"{location}: source UUID")

    visit(payload, "manifest")
    return findings


def secret_findings(manifest: PackageManifest) -> list[str]:
    findings: list[str] = []
    for location, text in free_text_fields(manifest):
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(f"{location}: possible {label}")
    return findings


def export_preview(manifest: PackageManifest) -> ExportPreview:
    fields = free_text_fields(manifest)
    urls = sorted({url for _, text in fields for url in _URL.findall(text)})
    return ExportPreview(
        package_id=manifest.package.id,
        version=manifest.package.version,
        manifest_sha256=manifest_sha256(manifest),
        resources=[resource.key for resource in manifest.resources],
        free_text_fields=[location for location, _ in fields],
        external_urls=urls,
        secret_findings=[*scrub_findings(manifest), *secret_findings(manifest)],
        requirements=manifest.requirements,
    )


def export_zip(manifest: PackageManifest) -> bytes:
    """ZIP with YAML manifest, one YAML per resource, integrity hashes.

    App bodies move to content-addressed assets; the resource YAML names the
    asset hash instead of inlining the body.
    """
    assets: dict[str, bytes] = {}
    resource_docs: dict[str, dict[str, Any]] = {}
    for resource in manifest.resources:
        doc = resource.model_dump(mode="json", exclude_none=True)
        body = doc.pop("body", None)
        if isinstance(body, str):
            digest = hashlib.sha256(body.encode()).hexdigest()
            assets[digest] = body.encode()
            doc["body_asset"] = digest
        resource_docs[resource.key] = doc
    manifest_doc = manifest.model_dump(mode="json", exclude_none=True)
    manifest_doc["resources"] = [
        {"key": resource.key, "kind": resource.kind} for resource in manifest.resources
    ]
    manifest_doc["integrity"] = {
        "manifest_sha256": manifest_sha256(manifest),
        "assets": {digest: len(data) for digest, data in sorted(assets.items())},
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "manifest.yaml", yaml.safe_dump(manifest_doc, sort_keys=False, allow_unicode=True)
        )
        for key, doc in resource_docs.items():
            archive.writestr(
                f"resources/{key.replace('/', '-')}.yaml",
                yaml.safe_dump(doc, sort_keys=False, allow_unicode=True),
            )
        for digest, data in sorted(assets.items()):
            archive.writestr(f"assets/{digest}", data)
    return buffer.getvalue()
