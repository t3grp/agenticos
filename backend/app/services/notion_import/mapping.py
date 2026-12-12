"""Notion database schema -> Virtual Table column plan.

The plan is keyed by Notion property id, not label: labels rename and repeat,
property ids do not. A writer resolves each key to the created/adopted
column's UUID. Column types are the Virtual Table registry's names
(``app/schemas/virtual_table.py`` ``ColumnTypeName``).

Mapping summary (also in the dry-run report):

===================  ==================  =====================================
Notion property      Virtual Table       Notes
===================  ==================  =====================================
title                text                the record's name
rich_text            long_text
number               number
select / status      single_select       options carried, colours dropped
multi_select         multi_select
date                 date or datetime    a range gains a ``<label> end`` column
checkbox             boolean
email / url / phone  email / url / phone invalid values snapshot to a warning
people               multi_user          values are emails; writer maps by email
files                long_text           file names listed; bytes not fetched (slice 1)
relation             link                placeholder until target table exists
rollup / formula     snapshot column     computed value frozen, reported
created/last_edited  datetime / text     provenance, also added for every row
unique_id            text                formatted prefix-number when present
verification         text                state snapshot
anything else        (skipped)           reported, never silently dropped
===================  ==================  =====================================

A property whose name looks like a credential is always skipped, whatever
its type, and its values are never read into a plan.
"""

from dataclasses import dataclass, field
from typing import Any

from app.services.notion_import.config import SECRET_PROPERTY_PATTERN, ImportConfig

PROPERTY_TYPE_MAP: dict[str, str] = {
    "title": "text",
    "rich_text": "long_text",
    "number": "number",
    "select": "single_select",
    "status": "single_select",
    "multi_select": "multi_select",
    "checkbox": "boolean",
    "email": "email",
    "url": "url",
    "phone_number": "phone",
    "people": "multi_user",
    "files": "long_text",
    "relation": "link",
    "created_time": "datetime",
    "last_edited_time": "datetime",
    "created_by": "text",
    "last_edited_by": "text",
    "unique_id": "text",
    "verification": "text",
    # date, formula and rollup are resolved per database/value below.
}

# Provenance is importer bookkeeping, not record content: these columns are
# created archived (hidden from the record UI, values retained for dedupe).
# There is deliberately no Source URL column: a link back to Notion is
# useless once the record lives here; relations recreate as internal links.
PROVENANCE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("__source_created_at", "Source created", "datetime"),
    ("__source_edited_at", "Source edited", "datetime"),
)


@dataclass(frozen=True)
class ColumnPlan:
    key: str  # Notion property id, or a provenance key above
    label: str
    column_type: str
    notion_type: str
    options: tuple[str, ...] = ()
    link_target_database_id: str | None = None
    note: str | None = None
    hidden: bool = False  # created archived: hidden in UI, values retained

    def as_column_input(self, link_table_id: str | None = None) -> dict[str, Any]:
        """The ``ColumnInput`` shape a writer submits to VirtualTableService."""
        data: dict[str, Any] = {"label": self.label[:64], "type": self.column_type}
        if self.options:
            data["options"] = [{"label": option[:64]} for option in self.options]
        if self.column_type == "link" and link_table_id:
            data["link_table_id"] = link_table_id
        if self.hidden:
            data["archived"] = True
        return data


@dataclass
class TablePlan:
    database_id: str
    title: str
    columns: list[ColumnPlan] = field(default_factory=list)
    skipped_properties: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    action: str = "create"  # create | adopt | excluded
    existing_table_id: str | None = None
    exclude_reason: str | None = None
    schema_diff: dict[str, list[str]] | None = None

    @property
    def title_key(self) -> str | None:
        for column in self.columns:
            if column.notion_type == "title":
                return column.key
        return None

    def column(self, key: str) -> ColumnPlan | None:
        return next((c for c in self.columns if c.key == key), None)


def plain_title(database: dict[str, Any]) -> str:
    title = database.get("title") or []
    if isinstance(title, str):
        return title
    return "".join(part.get("plain_text", "") for part in title if isinstance(part, dict)).strip()


def _options(prop: dict[str, Any], notion_type: str) -> tuple[str, ...]:
    config = prop.get(notion_type) or {}
    names = [o.get("name", "") for o in config.get("options", []) if isinstance(o, dict)]
    return tuple(dict.fromkeys(name for name in names if name))


def map_database(database: dict[str, Any], config: ImportConfig) -> TablePlan:
    """Plan one database. Excluded databases return a plan with no columns."""
    database_id = str(database.get("id", ""))
    title = plain_title(database) or "Untitled database"
    plan = TablePlan(database_id=database_id, title=title)
    reason = config.exclusion_reason(database_id, title)
    if reason:
        plan.action = "excluded"
        plan.exclude_reason = reason
        return plan
    if database_id in config.adopt_existing_tables:
        plan.action = "adopt"
        plan.existing_table_id = config.adopt_existing_tables[database_id]

    properties = database.get("properties") or {}
    for prop in properties.values():
        if not isinstance(prop, dict):
            continue
        prop_id = str(prop.get("id", ""))
        label = str(prop.get("name", "")).strip() or prop_id
        notion_type = str(prop.get("type", ""))
        if SECRET_PROPERTY_PATTERN.search(label):
            plan.skipped_properties.append(
                {"property_id": prop_id, "label": label, "reason": "name looks like a credential"}
            )
            continue
        if notion_type == "date":
            plan.columns.append(
                ColumnPlan(
                    prop_id, label, "datetime", notion_type,
                    note="date or datetime; ranges use the end column",
                )
            )
            plan.columns.append(
                ColumnPlan(
                    f"{prop_id}__end", f"{label} end", "datetime", "date_end",
                    note="range end, empty for single dates",
                )
            )
        elif notion_type in ("formula", "rollup"):
            plan.columns.append(
                ColumnPlan(
                    prop_id, label, "long_text", notion_type,
                    note="computed value snapshot; expression not migrated",
                )
            )
            plan.warnings.append(f"{label}: {notion_type} imported as a value snapshot")
        elif notion_type == "relation":
            target = str((prop.get("relation") or {}).get("database_id", "")) or None
            plan.columns.append(
                ColumnPlan(
                    prop_id, label, "link", notion_type,
                    link_target_database_id=target,
                    note="link placeholder until the target table is resolved",
                )
            )
            if target is None:
                plan.warnings.append(f"{label}: relation has no target database id")
        elif notion_type in PROPERTY_TYPE_MAP:
            note = None
            if notion_type == "people":
                note = "values are emails; writer maps to members, unmapped reported"
            elif notion_type == "files":
                note = "file names listed; bytes are not fetched in slice 1"
            plan.columns.append(
                ColumnPlan(
                    prop_id, label, PROPERTY_TYPE_MAP[notion_type], notion_type,
                    options=_options(prop, notion_type), note=note,
                )
            )
        else:
            plan.skipped_properties.append(
                {
                    "property_id": prop_id,
                    "label": label,
                    "reason": f"unsupported type {notion_type!r}",
                }
            )
    labels = {c.label.casefold() for c in plan.columns}
    for key, label, column_type in PROVENANCE_COLUMNS:
        if label.casefold() not in labels:
            plan.columns.append(ColumnPlan(key, label, column_type, "provenance", hidden=True))
    return plan


def diff_adopted_schema(
    plan: TablePlan, existing_columns: list[dict[str, Any]]
) -> dict[str, list[str]]:
    """Compare an adopted table's live columns with the plan, by label.

    Nothing is changed here: missing columns, extra columns and type
    mismatches are reported for the operator, who decides whether the
    existing table grows the missing columns before a write run.
    """
    existing = {
        str(c.get("label", "")).casefold(): str(c.get("type", "")) for c in existing_columns
    }
    planned = {c.label.casefold(): c for c in plan.columns}
    return {
        "missing_in_existing": sorted(planned[k].label for k in planned if k not in existing),
        "extra_in_existing": sorted(
            str(c.get("label", "")) for c in existing_columns
            if str(c.get("label", "")).casefold() not in planned
        ),
        "type_mismatch": sorted(
            f"{planned[k].label}: planned {planned[k].column_type}, existing {existing[k]}"
            for k in planned
            if k in existing and existing[k] != planned[k].column_type
            # A date column adopted as date still accepts the plan's datetimes
            # only if the operator widens it; report it, do not assume.
        ),
    }
