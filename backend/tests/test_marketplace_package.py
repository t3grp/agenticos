"""Marketplace package format, disclosure scan and export integrity."""

import io
import re
import zipfile
from uuid import uuid4

from app.schemas.marketplace import PackageManifest, WorkflowContent
from app.services.marketplace.install import MarketplaceService, plan_install
from app.services.marketplace.package import (
    catalog_packages,
    export_preview,
    export_zip,
    manifest_sha256,
    scrub_findings,
    secret_findings,
)
from app.workflows.graph.model import WorkflowGraph

UUID_PATTERN = re.compile(
    rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


def _manifest(**overrides: object) -> PackageManifest:
    payload: dict[str, object] = {
        "package": {
            "id": "com.example.invoice-desk",
            "name": "Invoice Desk",
            "version": "1.0.0",
            "publisher": {"display_name": "Example"},
        },
        "resources": [
            {
                "kind": "table",
                "key": "table/invoices",
                "name": "Invoices",
                "columns": [{"key": "total", "label": "Total", "type": "number"}],
            }
        ],
    }
    payload.update(overrides)
    return PackageManifest.model_validate(payload)


def test_curated_catalog_loads_and_exports_without_source_identity() -> None:
    packages = catalog_packages()
    assert [package.package.id for package in packages] == ["group.t3.document-extraction"]
    manifest = packages[0]
    assert scrub_findings(manifest) == []
    assert secret_findings(manifest) == []
    archive = zipfile.ZipFile(io.BytesIO(export_zip(manifest)))
    assert "manifest.yaml" in archive.namelist()
    blob = b"".join(archive.read(name) for name in archive.namelist())
    assert UUID_PATTERN.search(blob) is None
    assert b"{{model:extraction_model}}" in blob


def test_curated_workflows_rewire_to_valid_graphs() -> None:
    # Regression: template parts kept the package-local `node` key beside the
    # rewired `node_id`, so install failed graph validation.
    manifest = catalog_packages()[0]
    ids = {resource.key: uuid4() for resource in manifest.resources}
    service = MarketplaceService(None)  # type: ignore[arg-type]
    workflows = [r for r in manifest.resources if isinstance(r, WorkflowContent)]
    assert workflows
    for resource in workflows:
        graph = service._graph(
            resource, ids, {}, {"extraction_model": uuid4()}, []
        )
        WorkflowGraph.model_validate(graph)


def test_adversarial_scrub_refuses_marked_client_strings() -> None:
    manifest = _manifest(
        resources=[
            {
                "kind": "skill",
                "key": "skill/rules",
                "name": "rules",
                "content": (
                    "Client MARKED-CLIENT record 123e4567-e89b-12d3-a456-426614174000 "
                    "uses sk-live-marked-secret-value"
                ),
            }
        ]
    )
    findings = [*scrub_findings(manifest), *secret_findings(manifest)]
    assert any("source UUID" in finding for finding in findings)
    assert any("api key" in finding for finding in findings)
    preview = export_preview(manifest)
    assert preview.secret_findings == findings
    assert preview.free_text_fields


def test_plan_fingerprint_binds_manifest_hash() -> None:
    manifest = _manifest()
    plan = plan_install(manifest)
    assert plan.manifest_sha256 == manifest_sha256(manifest)
    assert plan.created == ["Table Invoices (1 columns)"]
    assert "tables:create" in plan.permissions
