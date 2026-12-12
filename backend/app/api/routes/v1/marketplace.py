"""Curated app marketplace: browse, consent plan, install, package export."""

from typing import Any

from uuid import UUID

from fastapi import APIRouter, Depends, Response

from app.api.deps import Auth, MarketplaceSvc, require
from app.core.exceptions import BadRequestError
from app.core.permissions import Perm
from app.schemas.marketplace import (
    AppExportRequest,
    CatalogEntry,
    ExportPreview,
    ExportRequest,
    InstallPlan,
    InstallReceipt,
    InstallRequest,
)
from app.services.marketplace.install import plan_install
from app.services.marketplace.export import export_app
from app.services.marketplace.package import export_preview, export_zip

router = APIRouter()


@router.get(
    "/packages", response_model=list[CatalogEntry], dependencies=[Depends(require(Perm.ARTIFACTS_VIEW))]
)
async def list_packages(service: MarketplaceSvc, ctx: Auth) -> Any:
    """Curated packages available to this organization."""
    return await service.catalog(ctx)


@router.get(
    "/packages/{package_id}/plan",
    response_model=InstallPlan,
    dependencies=[Depends(require(Perm.ARTIFACTS_VIEW))],
)
async def install_plan(package_id: str, service: MarketplaceSvc, ctx: Auth) -> Any:
    """Consent disclosure: exactly what install creates and needs."""
    return plan_install(service.package_or_404(package_id))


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
    return export_preview(service.package_or_404(package_id))


@router.post(
    "/packages/{package_id}/export", dependencies=[Depends(require(Perm.ARTIFACTS_EDIT))]
)
async def export_package(
    package_id: str, request: ExportRequest, service: MarketplaceSvc, ctx: Auth
) -> Response:
    """Download the package ZIP after publisher attestation."""
    if not request.attested:
        raise BadRequestError(
            message="Export requires attestation that the package contains no client data"
        )
    manifest = service.package_or_404(package_id)
    return Response(
        content=export_zip(manifest),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{manifest.package.id}-{manifest.package.version}.zip"'
            )
        },
    )


@router.post("/export/app/{artifact_id}/preview", response_model=ExportPreview)
async def preview_app_export(
    artifact_id: UUID,
    payload: AppExportRequest,
    ctx: Ctx = Depends(require_permission(Perm.ARTIFACTS_EDIT)),
    svc: MarketplaceSvc = Depends(get_marketplace_service),
) -> ExportPreview:
    manifest = await export_app(
        svc.db,
        ctx,
        artifact_id,
        package_id=payload.package_id,
        version=payload.version,
        publisher_name=payload.publisher_name,
    )
    return export_preview(manifest)


@router.post("/export/app/{artifact_id}")
async def download_app_export(
    artifact_id: UUID,
    payload: AppExportRequest,
    ctx: Ctx = Depends(require_permission(Perm.ARTIFACTS_EDIT)),
    svc: MarketplaceSvc = Depends(get_marketplace_service),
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
        headers={
            "Content-Disposition": f'attachment; filename="{manifest.package.id}.zip"'
        },
    )
