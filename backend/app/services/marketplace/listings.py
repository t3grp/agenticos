"""Listing store: publish curated package versions, resolve the catalog.

Repository-authored curated packages remain the seed catalog. A published
listing row for the same package id supersedes the seed at its version;
versions are immutable, so publishing an existing package id + version is
refused. Only `listed` rows are browsable or installable.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.exceptions import AlreadyExistsError, AuthorizationError, BadRequestError
from app.core.permissions import AuthContext
from app.db.models.marketplace_listing import MarketplaceListing
from app.schemas.marketplace import ListingRead, PackageManifest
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


def listing_read(row: MarketplaceListing) -> ListingRead:
    manifest = listing_manifest(row)
    return ListingRead(
        package_id=row.package_id,
        name=manifest.package.name,
        version=row.version,
        state=row.state,
        publisher=manifest.package.publisher.display_name,
        manifest_sha256=row.manifest_hash,
        state_reason=row.state_reason,
    )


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


async def catalog_entries(
    db: AsyncSession,
) -> list[tuple[PackageManifest, str, str | None]]:
    """Latest version per package with its listing state, seed included.

    The newest row governs: unpublishing or revoking the latest version
    hides the package from browse (the caller still shows it to an
    installer, flagged, so uninstall stays reachable).
    """
    latest: dict[str, tuple[PackageManifest, str, str | None]] = {
        manifest.package.id: (manifest, "listed", None) for manifest in catalog_packages()
    }
    for row in await all_listings(db):
        manifest = listing_manifest(row)
        current = latest.get(row.package_id)
        if current is None or version_key(row.version) >= version_key(current[0].package.version):
            latest[row.package_id] = (manifest, row.state, row.state_reason)
    return [latest[key] for key in sorted(latest)]


async def catalog_manifests(db: AsyncSession) -> list[PackageManifest]:
    return [manifest for manifest, state, _ in await catalog_entries(db) if state == "listed"]


_TRANSITIONS = {
    "listed": {"unlisted", "revoked"},
    "unlisted": {"listed", "revoked"},
    "revoked": set(),
}


async def set_listing_state(
    db: AsyncSession,
    ctx: AuthContext,
    package_id: str,
    version: str,
    state: str,
    *,
    reason: str = "",
) -> MarketplaceListing:
    """Unpublish, relist or revoke one version. Revoked is terminal.

    Unpublish removes the listing from browse; existing installs keep
    working and can uninstall, no new installs or updates. Revoke also
    flags installs in their catalog and blocks updates; it never deletes
    installer data or resources.
    """
    require_curator(ctx)
    row = await db.scalar(
        select(MarketplaceListing).where(
            MarketplaceListing.package_id == package_id,
            MarketplaceListing.version == version,
        )
    )
    if row is None:
        raise BadRequestError(message="Listing not found")
    if state not in _TRANSITIONS.get(row.state, set()):
        raise BadRequestError(
            message=f"Cannot move a {row.state} listing to {state}",
            details={"package_id": package_id, "version": version},
        )
    row.state = state
    row.state_reason = reason or None
    await db.flush()
    action = {
        "unlisted": "marketplace.unpublished",
        "listed": "marketplace.relisted",
        "revoked": "marketplace.revoked",
    }[state]
    await record_audit(
        db,
        actor_user_id=ctx.subject_id,
        organization_id=ctx.organization_id,
        action=action,
        target_type="marketplace_package",
        target_id=package_id,
        details={"version": version, "reason": reason},
    )
    return row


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


async def listing_state(db: AsyncSession, package_id: str, version: str) -> str:
    for row in await all_listings(db):
        if row.package_id == package_id and row.version == version:
            return row.state
    return "listed"  # repository seed
