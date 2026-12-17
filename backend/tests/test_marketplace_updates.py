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
