"""Listing store: publish curated package versions, resolve the catalog.

Repository-authored curated packages remain the seed catalog. A published
listing row for the same package id supersedes the seed at its version;
versions are immutable, so publishing an existing package id + version is
refused. Only ``listed`` rows are browsable or installable.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.exceptions import AlreadyExistsError, AuthorizationError, BadRequestError
from app.core.permissions import AuthContext
from app.db.models.marketplace_listing import MarketplaceListing
from app.schemas.marketplace import PackageManifest
from app.services.marketplace.package import (
    catalog_packages,
    manifest_sha256,
    scrub_findings,
    secret_findings,
)


def version_key(version: str) -> tuple[int, int, int]:
    parts = version.split(".")
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def require_curator(ctx: AuthContext) -> None:
    """Curated phase 1: publishing and listing state are deployment-admin acts."""
    if not ctx.is_app_admin:
        raise AuthorizationError(message="Only a deployment admin can publish curated packages")


async def all_listings(db: AsyncSession) -> list[MarketplaceListing]:
    rows = await db.scalars(select(MarketplaceListing))
    return sorted(rows, key=lambda row: (row.package_id, version_key(row.version)))


def listing_manifest(row: MarketplaceListing) -> PackageManifest:
    manifest = PackageManifest.model_validate(row.manifest)
    if manifest_sha256(manifest) != row.manifest_hash:
        raise BadRequestError(message="Listing integrity check failed")
    return manifest


async def publish_listing(
    db: AsyncSession, ctx: AuthContext, manifest: PackageManifest, *, attested: bool
) -> MarketplaceListing:
    require_curator(ctx)
    if not attested:
        raise BadRequestError(message="Publish requires publisher attestation")
    findings = [*scrub_findings(manifest), *secret_findings(manifest)]
    if findings:
        raise BadRequestError(
            message="Package disclosure scan found identity or secret material",
            details={"findings": findings},
        )
    existing = await db.scalar(
        select(MarketplaceListing).where(
            MarketplaceListing.package_id == manifest.package.id,
            MarketplaceListing.version == manifest.package.version,
        )
    )
    if existing is not None:
        raise AlreadyExistsError(
            message="Package version already published; publish a new version",
            details={"package_id": manifest.package.id, "version": manifest.package.version},
        )
    manifest = manifest.model_copy(deep=True)
    manifest.package.publisher.org = ctx.organization_id
    row = MarketplaceListing(
        package_id=manifest.package.id,
        version=manifest.package.version,
        state="listed",
        publisher_organization_id=ctx.organization_id,
        publisher_user_id=ctx.subject_id,
        manifest=manifest.model_dump(mode="json", exclude_none=True),
        manifest_hash=manifest_sha256(manifest),
    )
    db.add(row)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=ctx.subject_id,
        organization_id=ctx.organization_id,
        action="marketplace.published",
        target_type="marketplace_package",
        target_id=manifest.package.id,
        details={"version": manifest.package.version, "manifest_sha256": row.manifest_hash},
    )
    return row


async def catalog_manifests(db: AsyncSession) -> list[PackageManifest]:
    """Latest listed version per package, seed catalog included."""
    latest: dict[str, PackageManifest] = {
        manifest.package.id: manifest for manifest in catalog_packages()
    }
    for row in await all_listings(db):
        if row.state != "listed":
            # An unlisted/revoked row hides its version; an older listed
            # version (or the seed) stays the catalog entry.
            continue
        manifest = listing_manifest(row)
        current = latest.get(row.package_id)
        if current is None or version_key(row.version) >= version_key(current.package.version):
            latest[row.package_id] = manifest
    return [latest[key] for key in sorted(latest)]


async def resolve_manifest(
    db: AsyncSession, package_id: str, version: str | None = None
) -> PackageManifest | None:
    """A specific version (any state) or the latest listed version."""
    rows = [row for row in await all_listings(db) if row.package_id == package_id]
    if version is not None:
        for row in rows:
            if row.version == version:
                return listing_manifest(row)
        for manifest in catalog_packages():
            if manifest.package.id == package_id and manifest.package.version == version:
                return manifest
        return None
    for manifest in await catalog_manifests(db):
        if manifest.package.id == package_id:
            return manifest
    return None


async def listing_state(
    db: AsyncSession, package_id: str, version: str
) -> str:
    for row in await all_listings(db):
        if row.package_id == package_id and row.version == version:
            return row.state
    return "listed"  # repository seed
