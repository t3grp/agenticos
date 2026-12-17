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
    assert packages[0].package.version == "1.5.1"
    app = next(r for r in packages[0].resources if r.kind == "app")
    for marker in (
        "dx-split",
        "dx-progress",
        "nextToCheck",
        "Copy JSON",
        "Accept all",
        "dx-preview",
        "dx-view-text",
        "dx-box",
        "previewUrl",
    ):
        assert marker in app.body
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
        graph = service._graph(resource, ids, {}, {"extraction_model": uuid4()}, [])
        WorkflowGraph.model_validate(graph)
    # PDF route: render before agent.run, image passthrough on
    # UNSUPPORTED_FORMAT, policy survives install rewiring.
    extract = next(r for r in workflows if r.key == "workflow/extract-document")
    graph = service._graph(extract, ids, {}, {"extraction_model": uuid4()}, [])
    by_def = {}
    for node in graph["nodes"]:
        by_def.setdefault(node["definition_id"], []).append(node)
    assert by_def["convert.pdf_to_png"][0]["policy"] == {"on_error": "route"}
    assert by_def["error.handle"][0]["config"]["branches"] == [
        {"name": "image", "code": "UNSUPPORTED_FORMAT"}
    ]
    assert len(by_def["agent.run"]) == 2
    ports = {(e["source_port"], e["target_port"]) for e in graph["edges"]}
    assert ("error", "in") in ports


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


def test_curated_package_installs_end_to_end(monkeypatch) -> None:
    # Regression: graph-schema validation alone passed while install failed
    # twice in production - first a template part keeping its package-local
    # `node` key, then `bindings.0` type incompatibility (an Annotated file
    # list into `attachments`, a text record id into a `UUID` field). Run the
    # whole install path with downstream services mocked, but real graph
    # validation, agent spec and app binding/action construction.
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.core.permissions import AuthContext, OrgRoleName
    from app.schemas.marketplace import InstallRequest, TableContent
    from app.schemas.virtual_table import ColumnDef, OptionDef
    from app.services.marketplace import install as install_module
    from app.workflows.graph import validate as validate_module
    from app.workflows.graph.validate import validate_graph

    async def no_problems(*args: object, **kwargs: object) -> list:
        return []

    async def identity(db: object, ctx: object, graph: WorkflowGraph) -> WorkflowGraph:
        return graph

    # DB-backed checks (table/file/resource resolution) need live rows the
    # mocked install does not create; every structural rule still runs.
    monkeypatch.setattr(validate_module, "_table_binding_problems", no_problems)
    monkeypatch.setattr(validate_module, "file_binding_problems", no_problems)
    monkeypatch.setattr(validate_module, "_resource_problems", no_problems)
    monkeypatch.setattr(validate_module, "resolve_workflow_tools", identity)

    manifest = catalog_packages()[0]
    tables = {r.name: r for r in manifest.resources if isinstance(r, TableContent)}
    published: dict[str, object] = {}

    seeded: dict[str, object] = {}

    class FakeTables:
        def __init__(self, db: object) -> None: ...

        async def create_table(self, ctx: object, request: object) -> SimpleNamespace:
            resource = tables[request.name]  # type: ignore[attr-defined]
            return SimpleNamespace(
                id=uuid4(),
                name=request.name,  # type: ignore[attr-defined]
                columns=[
                    ColumnDef(
                        id=uuid4(),
                        label=c.label,
                        type=c.type,  # type: ignore[arg-type]
                        options=[OptionDef(id=uuid4(), label=o) for o in c.options],
                    )
                    for c in resource.columns
                ],
            )

        async def create_records(
            self, ctx: object, table_id: object, batch: object
        ) -> SimpleNamespace:
            seeded["batch"] = batch
            return SimpleNamespace(failed=[])

    class FakeSkills:
        def __init__(self, db: object) -> None: ...

        async def create(self, ctx: object, **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(id=uuid4(), name=kwargs["name"])

    class FakeWorkflows:
        def __init__(self, db: object) -> None: ...

        async def create(self, ctx: object, request: object) -> SimpleNamespace:
            return SimpleNamespace(id=uuid4(), name=request.name, draft_revision=1)  # type: ignore[attr-defined]

        async def update_draft(
            self, ctx: AuthContext, workflow_id: object, request: object
        ) -> SimpleNamespace:
            graph = WorkflowGraph.model_validate(request.graph)  # type: ignore[attr-defined]
            await validate_graph(AsyncMock(), ctx, graph)
            return SimpleNamespace(id=workflow_id, name="workflow", draft_revision=2)

        async def publish(self, *args: object) -> SimpleNamespace:
            return SimpleNamespace(id=args[1], name="workflow", draft_revision=3)

    class FakeAgents:
        def __init__(self, db: object) -> None: ...

        async def create(self, ctx: object, spec: object, **kwargs: object) -> SimpleNamespace:
            published["agent_spec"] = spec
            return SimpleNamespace(id=uuid4(), name=spec.name)  # type: ignore[attr-defined]

        async def publish(self, ctx: object, agent_id: object) -> SimpleNamespace:
            return SimpleNamespace(id=agent_id)

    async def fake_publish_with(db: object, **kwargs: object) -> SimpleNamespace:
        published.update(kwargs)
        for binding in kwargs["bindings"].values():  # type: ignore[attr-defined]
            labels = set(binding.fields.values())
            assert any(labels <= {c.label for c in t.columns} for t in tables.values())
        return SimpleNamespace(artifact_id=uuid4())

    monkeypatch.setattr(install_module, "VirtualTableService", FakeTables)
    monkeypatch.setattr(install_module, "SkillService", FakeSkills)
    monkeypatch.setattr(install_module, "WorkflowRegistryService", FakeWorkflows)
    monkeypatch.setattr(install_module, "AgentRegistryService", FakeAgents)
    monkeypatch.setattr(install_module, "publish_with", fake_publish_with)
    monkeypatch.setattr(install_module, "record_audit", AsyncMock())
    monkeypatch.setattr(install_module, "listing_state", AsyncMock(return_value="listed"))
    monkeypatch.setattr(install_module.receipts, "lock", AsyncMock())
    monkeypatch.setattr(install_module.receipts, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(install_module.receipts, "create", AsyncMock())

    async def run_install() -> object:
        service = MarketplaceService(AsyncMock())
        service.package_or_404 = AsyncMock(return_value=manifest)  # type: ignore[method-assign]
        ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role=OrgRoleName.OWNER.value)
        request = InstallRequest(
            fingerprint=plan_install(manifest).fingerprint,
            model_profile_ids={"extraction_model": uuid4()},
            include_seed=True,
        )
        return await service.install(ctx, manifest.package.id, request)

    receipt = asyncio.run(run_install())
    assert [resource.kind for resource in receipt.resources] == [  # type: ignore[attr-defined]
        "table",
        "table",
        "table",
        "skill",
        "workflow",
        "workflow",
        "agent",
        "app",
    ]
    assert receipt.app_id is not None  # type: ignore[attr-defined]
    assert len(published["actions"]) == 2  # type: ignore[arg-type]
    assert set(published["bindings"]) == {"documents", "definitions", "records"}  # type: ignore[arg-type]
    # Seed rows name select choices by label in the manifest; record creation
    # validates by option id, so the installer must resolve labels to the
    # created options' ids or every sample row is refused (#545).
    batch = seeded["batch"]
    assert len(batch.records) == 7  # type: ignore[attr-defined]
    document_types = {
        value
        for record in batch.records  # type: ignore[attr-defined]
        for value in record.values.values()
        if isinstance(value, str)
    }
    assert not document_types & {"invoice", "receipt", "contract"}


def test_seed_cell_value_resolves_select_labels_to_option_ids() -> None:
    from app.schemas.virtual_table import ColumnDef, OptionDef
    from app.services.marketplace.install import _seed_cell_value

    invoice, receipt = uuid4(), uuid4()
    single = ColumnDef(
        id=uuid4(),
        label="Document type",
        type="single_select",
        options=[OptionDef(id=invoice, label="invoice"), OptionDef(id=receipt, label="receipt")],
    )
    assert _seed_cell_value(single, "invoice") == str(invoice)
    assert _seed_cell_value(single, str(receipt)) == str(receipt)
    # Unknown labels pass through for the cell validator to refuse by name.
    assert _seed_cell_value(single, "passport") == "passport"
    assert _seed_cell_value(single, None) is None

    multi = ColumnDef(
        id=uuid4(),
        label="Tags",
        type="multi_select",
        options=[OptionDef(id=invoice, label="invoice"), OptionDef(id=receipt, label="receipt")],
    )
    assert _seed_cell_value(multi, ["invoice", "other"]) == [str(invoice), "other"]

    ambiguous = ColumnDef(
        id=uuid4(),
        label="Kind",
        type="single_select",
        options=[OptionDef(id=uuid4(), label="US"), OptionDef(id=uuid4(), label="us")],
    )
    assert _seed_cell_value(ambiguous, "Us") == "Us"

    text = ColumnDef(id=uuid4(), label="Title", type="text")
    assert _seed_cell_value(text, "invoice") == "invoice"


def test_provenance_maps_receipt_resources_to_their_app(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.core.permissions import AuthContext, OrgRoleName
    from app.services.marketplace import install as install_module
    from app.services.marketplace.install import receipt_key

    manifest = catalog_packages()[0]
    ids = {resource.key: uuid4() for resource in manifest.resources}
    row = SimpleNamespace(
        installation_key=receipt_key(manifest.package.id),
        resources={
            resource.key: {"kind": resource.kind, "id": str(ids[resource.key])}
            for resource in manifest.resources
        },
    )
    monkeypatch.setattr(
        install_module,
        "catalog_entries",
        AsyncMock(return_value=[(manifest, "listed", None)]),
    )
    monkeypatch.setattr(
        install_module.receipts,
        "list_for_organization",
        AsyncMock(return_value=[row, row]),
    )
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role=OrgRoleName.OWNER.value)
    apps = asyncio.run(MarketplaceService(AsyncMock()).provenance(ctx))
    assert len(apps) == 1
    assert apps[0].package_name == manifest.package.name
    kinds = {resource.kind for resource in apps[0].resources}
    assert {"app", "table", "workflow", "agent", "skill"} <= kinds
