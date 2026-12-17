"""Curated app marketplace: browse, consent plan, install, package export."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.api.deps import Auth, MarketplaceSvc, require
from app.core.exceptions import BadRequestError
from app.core.permissions import Perm
from app.schemas.marketplace import (
    AppExportRequest,
    AppProvenance,
    CatalogEntry,
    ExportPreview,
    ExportRequest,
    InstallPlan,
    InstallReceipt,
    InstallRequest,
    ListingRead,
    ListingStateRequest,
    UninstallReceipt,
    UninstallRequest,
    UpdatePlan,
    UpdateReceipt,
    UpdateRequest,
)
from app.services.marketplace.export import export_app
from app.services.marketplace.install import plan_install
from app.services.marketplace.listings import (
    all_listings,
    listing_read,
    publish_listing,
    set_listing_state,
)
from app.services.marketplace.package import export_preview, export_zip
from app.services.marketplace.updates import MarketplaceUpdates, uninstall

router = APIRouter()


@router.get(
    "/packages",
    response_model=list[CatalogEntry],
    dependencies=[Depends(require(Perm.ARTIFACTS_VIEW))],
)
async def list_packages(service: MarketplaceSvc, ctx: Auth) -> Any:
    """Curated packages available to this organization."""
    return await service.catalog(ctx)


@router.get(
    "/provenance",
    response_model=list[AppProvenance],
    dependencies=[Depends(require(Perm.ARTIFACTS_VIEW))],
)
async def app_provenance(service: MarketplaceSvc, ctx: Auth) -> Any:
    """Installed apps with their linked automations, tables, agents, skills."""
    return await service.provenance(ctx)


@router.get(
    "/packages/{package_id}/plan",
    response_model=InstallPlan,
    dependencies=[Depends(require(Perm.ARTIFACTS_VIEW))],
)
async def install_plan(package_id: str, service: MarketplaceSvc, ctx: Auth) -> Any:
    """Consent disclosure: exactly what install creates and needs."""
    return plan_install(await service.package_or_404(package_id))


@router.post("/packages/{package_id}/install", response_model=InstallReceipt)
async def install_package(
    package_id: str, request: InstallRequest, service: MarketplaceSvc, ctx: Auth
) -> Any:
    """Clone the package into the caller's organization; installer owns the copy."""
    return await service.install(ctx, package_id, request)


@router.get(
    "/packages/{package_id}/export-preview",
    response_model=ExportPreview,
    dependencies=[Depends(require(Perm.ARTIFACTS_EDIT))],
)
async def package_export_preview(package_id: str, service: MarketplaceSvc, ctx: Auth) -> Any:
    """Disclosure preview: free-text locations, external URLs, scan findings."""
    return export_preview(await service.package_or_404(package_id))


@router.post("/packages/{package_id}/export", dependencies=[Depends(require(Perm.ARTIFACTS_EDIT))])
async def export_package(
    package_id: str, request: ExportRequest, service: MarketplaceSvc, ctx: Auth
) -> Response:
    """Download the package ZIP after publisher attestation."""
    if not request.attested:
        raise BadRequestError(
            message="Export requires attestation that the package contains no client data"
        )
    manifest = await service.package_or_404(package_id)
    return Response(
        content=export_zip(manifest),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{manifest.package.id}-{manifest.package.version}.zip"'
            )
        },
    )


@router.post(
    "/export/app/{artifact_id}/preview",
    response_model=ExportPreview,
    dependencies=[Depends(require(Perm.ARTIFACTS_EDIT))],
)
async def preview_app_export(
    artifact_id: UUID,
    payload: AppExportRequest,
    ctx: Auth,
    svc: MarketplaceSvc,
) -> ExportPreview:
    manifest = await export_app(
        svc.db,
        ctx,
        artifact_id,
        package_id=payload.package_id,
        version=payload.version,
        publisher_name=payload.publisher_name,
        summary=payload.summary,
        category=payload.category,
        license_name=payload.license,
        attribution=payload.attribution,
    )
    return export_preview(manifest)


@router.post("/export/app/{artifact_id}", dependencies=[Depends(require(Perm.ARTIFACTS_EDIT))])
async def download_app_export(
    artifact_id: UUID,
    payload: AppExportRequest,
    ctx: Auth,
    svc: MarketplaceSvc,
) -> Response:
    if not payload.attested:
        raise BadRequestError(message="Export requires publisher attestation")
    manifest = await export_app(
        svc.db,
        ctx,
        artifact_id,
        package_id=payload.package_id,
        version=payload.version,
        publisher_name=payload.publisher_name,
        summary=payload.summary,
        category=payload.category,
        license_name=payload.license,
        attribution=payload.attribution,
    )
    preview = export_preview(manifest)
    if preview.secret_findings:
        raise BadRequestError(
            message="Package disclosure scan found identity or secret material",
            details={"findings": preview.secret_findings},
        )
    return Response(
        content=export_zip(manifest),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{manifest.package.id}.zip"'},
    )


@router.get("/listings", response_model=list[ListingRead])
async def list_listings(service: MarketplaceSvc, ctx: Auth) -> Any:
    """Every published version and its state; curator view."""
    from app.services.marketplace.listings import require_curator

    require_curator(ctx)
    return [listing_read(row) for row in await all_listings(service.db)]


@router.post(
    "/publish/app/{artifact_id}",
    response_model=ListingRead,
    dependencies=[Depends(require(Perm.ARTIFACTS_EDIT))],
)
async def publish_app(
    artifact_id: UUID,
    payload: AppExportRequest,
    ctx: Auth,
    svc: MarketplaceSvc,
) -> ListingRead:
    """Publish a curated listing version from an app's served closure."""
    manifest = await export_app(
        svc.db,
        ctx,
        artifact_id,
        package_id=payload.package_id,
        version=payload.version,
        publisher_name=payload.publisher_name,
        summary=payload.summary,
        category=payload.category,
        license_name=payload.license,
        attribution=payload.attribution,
    )
    row = await publish_listing(svc.db, ctx, manifest, attested=payload.attested)
    return listing_read(row)


@router.get(
    "/packages/{package_id}/update-plan",
    response_model=UpdatePlan,
    dependencies=[Depends(require(Perm.ARTIFACTS_VIEW))],
)
async def update_plan(package_id: str, service: MarketplaceSvc, ctx: Auth) -> Any:
    """Per-resource diff for the opt-in update; nothing applies here."""
    return await MarketplaceUpdates(service).plan(ctx, package_id)


@router.post("/packages/{package_id}/update", response_model=UpdateReceipt)
async def update_package(
    package_id: str, request: UpdateRequest, service: MarketplaceSvc, ctx: Auth
) -> Any:
    """Apply the reviewed update; edited resources keep the installer's copy."""
    return await MarketplaceUpdates(service).apply(ctx, package_id, request)


@router.post("/listings/{package_id}/{version}/unpublish", response_model=ListingRead)
async def unpublish_listing(
    package_id: str,
    version: str,
    request: ListingStateRequest,
    service: MarketplaceSvc,
    ctx: Auth,
) -> Any:
    """Remove from browse; installs keep working, no new installs/updates."""
    row = await set_listing_state(
        service.db, ctx, package_id, version, "unlisted", reason=request.reason
    )
    return listing_read(row)


@router.post("/listings/{package_id}/{version}/relist", response_model=ListingRead)
async def relist_listing(
    package_id: str,
    version: str,
    request: ListingStateRequest,
    service: MarketplaceSvc,
    ctx: Auth,
) -> Any:
    row = await set_listing_state(
        service.db, ctx, package_id, version, "listed", reason=request.reason
    )
    return listing_read(row)


@router.post("/listings/{package_id}/{version}/revoke", response_model=ListingRead)
async def revoke_listing(
    package_id: str,
    version: str,
    request: ListingStateRequest,
    service: MarketplaceSvc,
    ctx: Auth,
) -> Any:
    """Safety path: flagged in installers' catalogs, updates blocked, data kept."""
    row = await set_listing_state(
        service.db, ctx, package_id, version, "revoked", reason=request.reason
    )
    return listing_read(row)


@router.post("/packages/{package_id}/uninstall", response_model=UninstallReceipt)
async def uninstall_package(
    package_id: str, request: UninstallRequest, service: MarketplaceSvc, ctx: Auth
) -> Any:
    """Remove unedited clones; edited resources and rows are kept."""
    return await uninstall(service, ctx, package_id, request)
