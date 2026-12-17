"""Update diff: additive vs destructive schema, requirement widening."""

from app.schemas.marketplace import PackageManifest
from app.services.marketplace.updates import diff_manifests, requirement_changes


def _manifest(version: str, columns: list[dict], **extra: object) -> PackageManifest:
    payload: dict[str, object] = {
        "package": {
            "id": "com.example.invoice-desk",
            "name": "Invoice Desk",
            "version": version,
            "publisher": {"display_name": "T3"},
        },
        "resources": [
            {"kind": "table", "key": "table/invoices", "name": "Invoices", "columns": columns}
        ],
    }
    payload.update(extra)
    return PackageManifest.model_validate(payload)


def test_additive_column_is_not_destructive() -> None:
    old = _manifest("1.0.0", [{"key": "total", "label": "Total", "type": "number"}])
    new = _manifest(
        "1.1.0",
        [
            {"key": "total", "label": "Total", "type": "number"},
            {"key": "due", "label": "Due", "type": "date"},
        ],
    )
    [diff] = diff_manifests(old, new)
    assert diff.change == "changed"
    assert diff.destructive is False
    assert diff.details == ["column added: Due"]


def test_removed_and_retyped_columns_are_destructive() -> None:
    old = _manifest(
        "1.0.0",
        [
            {"key": "total", "label": "Total", "type": "number"},
            {"key": "note", "label": "Note", "type": "text"},
        ],
    )
    new = _manifest("2.0.0", [{"key": "total", "label": "Total", "type": "text"}])
    [diff] = diff_manifests(old, new)
    assert diff.destructive is True
    assert "column removed: Note" in diff.details
    assert any("retyped" in detail for detail in diff.details)


def test_added_removed_and_requirement_changes() -> None:
    old = _manifest("1.0.0", [{"key": "total", "label": "Total", "type": "number"}])
    new = _manifest(
        "1.1.0",
        [{"key": "total", "label": "Total", "type": "number"}],
        requirements={"secrets": [{"key": "api_key", "label": "API key"}]},
    )
    assert requirement_changes(old, new) == ["new secret requirement: api_key"]
    [diff] = diff_manifests(old, new)
    assert diff.change == "unchanged"


def test_plan_refreshes_legacy_install_without_baseline(monkeypatch) -> None:
    """Seed installs from a superseded version have no baseline manifest.

    Regression: update-plan raised "Package version not found", so the
    Marketplace page never rendered the Apply update button.
    """
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.core.permissions import AuthContext, OrgRoleName
    from app.services.marketplace import updates as updates_module
    from app.services.marketplace.package import manifest_from_snapshot, manifest_snapshot
    from app.services.marketplace.updates import MarketplaceUpdates

    target = _manifest("1.5.1", [{"key": "total", "label": "Total", "type": "number"}])
    assert manifest_from_snapshot(manifest_snapshot(target)) == target
    assert manifest_from_snapshot(None) is None
    assert manifest_from_snapshot("not json") is None

    row = SimpleNamespace(
        resources={
            "table/invoices": {"kind": "table", "id": str(uuid4())},
            "__meta__": {"kind": "meta", "id": str(uuid4()), "version": "1.2.0"},
        }
    )

    async def resolve(_db: object, _package_id: str, version: str | None = None):
        return target if version is None else None

    monkeypatch.setattr(updates_module.receipts, "get", AsyncMock(return_value=row))
    monkeypatch.setattr(updates_module, "resolve_manifest", resolve)
    monkeypatch.setattr(updates_module, "listing_state", AsyncMock(return_value="listed"))
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role=OrgRoleName.OWNER.value)
    service = SimpleNamespace(db=AsyncMock())
    plan = asyncio.run(MarketplaceUpdates(service).plan(ctx, target.package.id))
    assert plan.installed_version == "1.2.0"
    assert plan.target_version == "1.5.1"
    [diff] = plan.resources
    assert diff.change == "changed"
    assert diff.edited is False
    assert "refreshed" in diff.details[0]


def _full_manifest(version: str, columns: list[dict], fields: dict, sort_by: str, body: str):
    return PackageManifest.model_validate(
        {
            "package": {
                "id": "com.example.invoice-desk",
                "name": "Invoice Desk",
                "version": version,
                "publisher": {"display_name": "T3"},
            },
            "app_key": "app/invoice-desk",
            # App first on purpose: apply must reorder by dependency, not
            # manifest or alphabetical key order.
            "resources": [
                {
                    "kind": "app",
                    "key": "app/invoice-desk",
                    "name": "invoice-desk",
                    "title": "Invoice Desk",
                    "body": body,
                    "agent_key": "agent/desk",
                    "bindings": {
                        "invoices": {
                            "table_key": "table/invoices",
                            "fields": fields,
                            "sort_by": sort_by,
                            "sort_direction": "desc",
                            "limit": 50,
                        }
                    },
                    "actions": [
                        {"label": "Chase", "workflow_key": "workflow/chase"},
                        {"label": "Ask", "agent_key": "agent/desk"},
                    ],
                },
                {
                    "kind": "agent",
                    "key": "agent/desk",
                    "name": "Desk",
                    "instructions": "Help.",
                    "table_keys": ["table/invoices"],
                    "workflow_keys": ["workflow/chase"],
                },
                {
                    "kind": "workflow",
                    "key": "workflow/chase",
                    "name": "Chase",
                    "graph": {
                        "entry": "start",
                        "nodes": [{"key": "start", "definition_id": "trigger.manual"}],
                        "edges": [],
                        "bindings": [],
                    },
                },
                {"kind": "table", "key": "table/invoices", "name": "Invoices", "columns": columns},
            ],
        }
    )


def _apply_schema_change(monkeypatch, *, app_changed: bool):
    """Apply v1 -> v2: Total retyped number->text, Due column added.

    The fake table only gains the new schema when update_schema runs, and
    the fake publish resolves binding labels against the table as it stands
    at publish time, so publishing the page before the table (or carrying
    the old bindings forward) fails here the way it staled in production.
    """
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.core.permissions import AuthContext, OrgRoleName
    from app.schemas.marketplace import UpdateRequest
    from app.services.marketplace import updates as updates_module
    from app.services.marketplace.package import manifest_snapshot
    from app.services.marketplace.updates import MarketplaceUpdates, update_fingerprint

    installed = _full_manifest(
        "1.0.0",
        [{"key": "total", "label": "Total", "type": "number"}],
        {"total": "total"},
        "total",
        "<html>v1</html>",
    )
    target = _full_manifest(
        "2.0.0",
        [
            {"key": "total", "label": "Total", "type": "text"},
            {"key": "due", "label": "Due", "type": "date"},
        ],
        {"total": "total", "due": "due"} if app_changed else {"total": "total"},
        "due" if app_changed else "total",
        "<html>v2</html>" if app_changed else "<html>v1</html>",
    )
    ids = {resource.key: uuid4() for resource in target.resources}
    row = SimpleNamespace(
        resources={
            **{
                resource.key: {"kind": resource.kind, "id": str(ids[resource.key])}
                for resource in target.resources
            },
            "__meta__": {
                "kind": "meta",
                "id": str(ids["app/invoice-desk"]),
                "version": "1.0.0",
                "manifest": manifest_snapshot(installed),
            },
        }
    )

    def column(label: str, type_: str, column_id=None):
        return SimpleNamespace(
            id=column_id or uuid4(),
            label=label,
            type=type_,
            archived=False,
            nullable=True,
            default=None,
            options=[],
            link_table_id=None,
            formula=None,
        )

    order: list[str] = []
    state = SimpleNamespace(columns=[column("Total", "number")], schema_version=1)

    class FakeTables:
        def __init__(self, _db: object) -> None:
            pass

        async def describe_table(self, _ctx: object, _table_id: object):
            return state

        async def update_schema(self, _ctx: object, _table_id: object, schema) -> None:
            order.append("table")
            known = {item.label: item.id for item in state.columns}
            state.columns = [
                column(item.label, item.type, item.id or known.get(item.label))
                for item in schema.columns
            ]
            state.schema_version += 1

    published: dict = {}

    async def fake_publish(_db: object, **kwargs: object):
        order.append("app")
        labels = {item.label for item in state.columns}
        for binding in kwargs["bindings"].values():  # type: ignore[attr-defined]
            assert set(binding.fields.values()) <= labels
            assert binding.sort is None or binding.sort.by in labels
        published.update(kwargs)
        return SimpleNamespace(artifact_id=ids["app/invoice-desk"])

    async def resolve(_db: object, _package_id: str, version: str | None = None):
        return target if version is None else installed

    monkeypatch.setattr(updates_module.receipts, "get", AsyncMock(return_value=row))
    monkeypatch.setattr(updates_module.receipts, "update", AsyncMock())
    monkeypatch.setattr(updates_module, "resolve_manifest", resolve)
    monkeypatch.setattr(updates_module, "listing_state", AsyncMock(return_value="listed"))
    monkeypatch.setattr(updates_module, "record_audit", AsyncMock())
    monkeypatch.setattr(updates_module, "VirtualTableService", FakeTables)
    monkeypatch.setattr(updates_module, "publish_with", fake_publish)

    db = AsyncMock()
    db.get = AsyncMock(return_value=SimpleNamespace(name="invoice-desk", title="Invoice Desk"))
    ctx = AuthContext(user_id=uuid4(), organization_id=uuid4(), role=OrgRoleName.OWNER.value)
    request = UpdateRequest(
        fingerprint=update_fingerprint(installed, target), confirm_destructive=True
    )
    receipt = asyncio.run(
        MarketplaceUpdates(SimpleNamespace(db=db)).apply(ctx, target.package.id, request)
    )
    return receipt, order, published, ids


def test_apply_rebinds_page_after_schema_change(monkeypatch) -> None:
    receipt, order, published, ids = _apply_schema_change(monkeypatch, app_changed=True)
    # Table schema lands before the page republishes against it.
    assert order == ["table", "app"]
    assert receipt.applied == ["table/invoices", "app/invoice-desk"]
    binding = published["bindings"]["invoices"]
    assert binding.table == str(ids["table/invoices"])
    assert binding.fields == {"total": "Total", "due": "Due"}
    assert binding.sort.by == "Due"
    assert binding.sort.direction == "desc"
    assert binding.limit == 50
    assert published["table_grants"] == {ids["table/invoices"]: frozenset({"read"})}
    actions = {(action.workflow, action.agent, action.label) for action in published["actions"]}
    assert actions == {
        (str(ids["workflow/chase"]), None, "Chase"),
        (None, str(ids["agent/desk"]), "Ask"),
    }
    assert published["workflow_ids"] == [ids["workflow/chase"]]
    assert published["agent_ids"] == [ids["agent/desk"]]


def test_apply_rebinds_unchanged_page_when_bound_table_changes(monkeypatch) -> None:
    receipt, order, published, _ids = _apply_schema_change(monkeypatch, app_changed=False)
    assert order == ["table", "app"]
    assert receipt.applied == ["table/invoices", "app/invoice-desk"]
    assert any("rebound" in note for note in receipt.notes)
    assert published["bindings"]["invoices"].fields == {"total": "Total"}
