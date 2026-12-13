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
