"""One Notion page (a database row) -> one record plan.

Values are keyed by Notion property id (the column plan's key). People
values are email addresses, relation values are source page ids and file
values are names: placeholders a writer resolves against members, the id
map and the attachment list. Anything that cannot be represented becomes a
warning on the record, never a silent drop, and credential-looking
properties are not read at all (they have no column plan).
"""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from app.services.notion_import.blocks import blocks_to_markdown
from app.services.notion_import.mapping import TablePlan

CellValue = str | int | float | bool | list[str] | None


@dataclass
class RecordPlan:
    database_id: str
    page_id: str
    external_id: str  # "notion:<page-id>", the idempotent upsert key
    title: str
    match_date: str | None  # for the title+date fallback conflict check
    values: dict[str, CellValue] = field(default_factory=dict)
    body_markdown: str = ""
    attachments: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    broken_links: list[str] = field(default_factory=list)
    action: str = "create"  # create | update | unchanged | conflict | skipped_resume
    conflict: dict[str, Any] | None = None

    @property
    def checksum(self) -> str:
        canonical = json.dumps(
            {"external_id": self.external_id, "values": self.values, "body": self.body_markdown},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _plain(parts: Any) -> str:
    if not isinstance(parts, list):
        return ""
    return "".join(str(p.get("plain_text", "")) for p in parts if isinstance(p, dict))


def _person(person: Any) -> tuple[str | None, str]:
    if not isinstance(person, dict):
        return None, ""
    email = (person.get("person") or {}).get("email")
    return (str(email) if email else None), str(person.get("name", ""))


def _datetime(value: str) -> str:
    """A Notion date/datetime as a Virtual Table datetime cell.

    Date-only values become midnight UTC; the column note says so, and the
    alternative (truncating real datetimes to dates) loses more.
    """
    if "T" not in value:
        return f"{value}T00:00:00Z"
    return value.replace("+00:00", "Z")


def _snapshot(value: Any) -> CellValue:
    """A formula/rollup result frozen as text, whatever its source type."""
    if value is None:
        return None
    if isinstance(value, dict):
        kind = str(value.get("type", ""))
        inner = value.get(kind)
        if kind == "date" and isinstance(inner, dict):
            return str(inner.get("start") or "") or None
        if kind in ("number", "boolean"):
            return str(inner) if inner is not None else None
        if kind in ("string", "title", "rich_text"):
            return _plain(inner) if isinstance(inner, list) else (str(inner) if inner else None)
        if kind == "array" and isinstance(inner, list):
            parts = [_snapshot(item) for item in inner]
            return ", ".join(str(p) for p in parts if p) or None
        return None
    return str(value)


def convert_page(
    page: dict[str, Any],
    plan: TablePlan,
    blocks: list[dict[str, Any]] | None = None,
    *,
    known_page_ids: set[str] | None = None,
    id_map: dict[str, str] | None = None,
) -> RecordPlan:
    page_id = str(page.get("id", ""))
    record = RecordPlan(
        database_id=plan.database_id,
        page_id=page_id,
        external_id=f"notion:{page_id}",
        title="",
        match_date=None,
    )
    properties = page.get("properties") or {}
    by_id = {
        str(prop.get("id", "")): prop for prop in properties.values() if isinstance(prop, dict)
    }
    for column in plan.columns:
        if column.notion_type == "provenance":
            continue
        if column.notion_type == "date_end":
            continue  # filled from the date property below
        prop = by_id.get(column.key)
        if prop is None:
            continue
        notion_type = column.notion_type
        raw = prop.get(notion_type)
        value: CellValue = None
        if notion_type in ("title", "rich_text"):
            value = _plain(raw) or None
            if notion_type == "title":
                record.title = str(value or "")
        elif notion_type == "number":
            value = raw if isinstance(raw, int | float) and not isinstance(raw, bool) else None
        elif notion_type in ("select", "status"):
            value = str(raw.get("name")) if isinstance(raw, dict) and raw.get("name") else None
        elif notion_type == "multi_select":
            names = [str(o["name"]) for o in raw or [] if isinstance(o, dict) and o.get("name")]
            value = names or None
        elif notion_type == "checkbox":
            value = bool(raw)
        elif notion_type in ("email", "url", "phone_number"):
            value = str(raw) if raw else None
        elif notion_type == "date":
            if isinstance(raw, dict) and raw.get("start"):
                start, end = str(raw["start"]), raw.get("end")
                value = _datetime(start)
                if record.match_date is None:
                    record.match_date = start[:10]
                if end:
                    record.values[f"{column.key}__end"] = _datetime(str(end))
        elif notion_type == "people":
            emails: list[str] = []
            for person in raw or []:
                email, name = _person(person)
                if email:
                    emails.append(email)
                else:
                    record.warnings.append(
                        f"{column.label}: person {name or '(unnamed)'} has no email; not mapped"
                    )
            value = emails or None
        elif notion_type == "files":
            names: list[str] = []
            for item in raw or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "file"))
                names.append(name)
                kind = str(item.get("type", "file"))
                external_url = (
                    str((item.get("external") or {}).get("url", "")) if kind == "external" else ""
                )
                record.attachments.append(
                    {"name": name, "kind": "file", "source": kind, "external_url": external_url}
                )
            value = ", ".join(names) or None
        elif notion_type == "relation":
            targets = [str(r["id"]) for r in raw or [] if isinstance(r, dict) and r.get("id")]
            value = targets or None
            if known_page_ids is not None:
                for target in targets:
                    if target not in known_page_ids:
                        record.warnings.append(
                            f"{column.label}: relation target {target} is not in the import census"
                        )
                        record.broken_links.append(target)
        elif notion_type in ("formula", "rollup"):
            value = _snapshot(raw)
        elif notion_type in ("created_time", "last_edited_time"):
            value = _datetime(str(raw)) if raw else None
        elif notion_type in ("created_by", "last_edited_by"):
            email, name = _person(raw)
            value = email or name or None
        elif notion_type == "unique_id":
            if isinstance(raw, dict) and raw.get("number") is not None:
                prefix = str(raw.get("prefix") or "")
                value = f"{prefix}-{raw['number']}" if prefix else str(raw["number"])
        elif notion_type == "verification":
            value = str(raw.get("state")) if isinstance(raw, dict) and raw.get("state") else None
        if value is not None:
            record.values[column.key] = value
    if record.match_date is None and page.get("created_time"):
        record.match_date = str(page["created_time"])[:10]
    for key, source in (
        ("__source_created_at", page.get("created_time")),
        ("__source_edited_at", page.get("last_edited_time")),
        ("__source_url", page.get("url")),
    ):
        if source and plan.column(key) is not None:
            record.values[key] = _datetime(str(source)) if "T" in str(source) else str(source)
    body = blocks_to_markdown(blocks or [], id_map)
    record.body_markdown = body.markdown
    record.attachments.extend(body.attachments)
    record.warnings.extend(body.warnings)
    record.broken_links.extend(body.broken_links)
    return record
