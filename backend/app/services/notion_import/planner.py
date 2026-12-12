"""Plan an import: census, mapping, dedupe, conflicts, checkpoint, audit.

Planning is pure: it reads a census (databases, pages, blocks) plus a
snapshot of what the target already holds, and produces a plan and a
report. Dry-run is planning and stopping. The writer executes a plan only
behind the config's two write switches.

Existing data is expected, not exceptional: some content may already have
been ported into the target by hand or an earlier tool. Dedupe is by
external id (``notion:<page-id>``) first. When no external id matches, a
title+date match against an existing record is a *conflict* in the report -
never a silent overwrite and never an automatic merge; the operator
resolves it (adopt the record by stamping its external id, rename, or
exclude) and re-runs. An existing table can be adopted by mapping its id
in the config; its schema is diffed, not altered, by planning.
"""

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.services.notion_import.config import ImportConfig
from app.services.notion_import.convert import RecordPlan, convert_page
from app.services.notion_import.mapping import TablePlan, diff_adopted_schema, map_database


@dataclass
class Checkpoint:
    """Resume state: what a previous run finished, and the id map it built."""

    run_id: str = ""
    completed_database_ids: list[str] = field(default_factory=list)
    completed_page_ids: list[str] = field(default_factory=list)
    id_map: dict[str, str] = field(default_factory=dict)  # notion page id -> target record id

    def save(self, path: str | Path) -> None:
        target = Path(path)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(self.__dict__, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)  # atomic: a crash never leaves a torn checkpoint

    @classmethod
    def load(cls, path: str | Path) -> "Checkpoint":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            run_id=str(data.get("run_id", "")),
            completed_database_ids=list(data.get("completed_database_ids", [])),
            completed_page_ids=list(data.get("completed_page_ids", [])),
            id_map=dict(data.get("id_map", {})),
        )


@dataclass
class ImportPlan:
    tables: list[TablePlan]
    records: list[RecordPlan]
    audit_events: list[dict[str, Any]]
    checkpoint: Checkpoint
    dry_run: bool

    def report(self) -> dict[str, Any]:
        """The dry-run / verification report: counts, checksums, mapping."""
        databases: list[dict[str, Any]] = []
        for table in self.tables:
            rows = [r for r in self.records if r.database_id == table.database_id]
            aggregate = hashlib.sha256(
                "".join(sorted(r.checksum for r in rows)).encode("utf-8")
            ).hexdigest()
            databases.append(
                {
                    "database_id": table.database_id,
                    "title": table.title,
                    "action": table.action,
                    "existing_table_id": table.existing_table_id,
                    "exclude_reason": table.exclude_reason,
                    "columns": [
                        {
                            "key": c.key,
                            "label": c.label,
                            "notion_type": c.notion_type,
                            "column_type": c.column_type,
                            "options": list(c.options),
                            "link_target_database_id": c.link_target_database_id,
                            "note": c.note,
                        }
                        for c in table.columns
                    ],
                    "skipped_properties": table.skipped_properties,
                    "schema_diff": table.schema_diff,
                    "warnings": table.warnings,
                    "counts": {
                        "source_rows": len(rows),
                        "create": sum(r.action == "create" for r in rows),
                        "update": sum(r.action == "update" for r in rows),
                        "unchanged": sum(r.action == "unchanged" for r in rows),
                        "conflict": sum(r.action == "conflict" for r in rows),
                        "skipped_resume": sum(r.action == "skipped_resume" for r in rows),
                        "attachments_listed": sum(len(r.attachments) for r in rows),
                        "broken_links": sum(len(r.broken_links) for r in rows),
                    },
                    "checksum": aggregate,
                    "conflicts": [r.conflict for r in rows if r.conflict],
                    "record_warnings": [
                        {"page_id": r.page_id, "warnings": r.warnings} for r in rows if r.warnings
                    ],
                }
            )
        return {
            "dry_run": self.dry_run,
            "run_id": self.checkpoint.run_id,
            "databases": databases,
            "totals": {
                "databases": len(self.tables),
                "excluded_databases": sum(t.action == "excluded" for t in self.tables),
                "adopted_tables": sum(t.action == "adopt" for t in self.tables),
                "records": len(self.records),
                "conflicts": sum(r.action == "conflict" for r in self.records),
            },
            "audit_events": self.audit_events,
        }


def _audit(events: list[dict[str, Any]], action: str, **details: Any) -> None:
    events.append(
        {"at": datetime.now(UTC).isoformat(), "action": action, "details": details}
    )


def plan_import(
    databases: list[dict[str, Any]],
    pages_by_database: dict[str, list[dict[str, Any]]],
    blocks_by_page: dict[str, list[dict[str, Any]]] | None,
    config: ImportConfig,
    *,
    existing_tables: dict[str, dict[str, Any]] | None = None,
    existing_records: list[dict[str, Any]] | None = None,
    checkpoint: Checkpoint | None = None,
    run_id: str = "",
) -> ImportPlan:
    """Build the plan. ``existing_*`` describe the target as it already is.

    ``existing_tables`` maps a Notion database id to
    ``{"table_id": ..., "columns": [{"label": ..., "type": ...}]}`` for an
    adopted table. ``existing_records`` items carry ``database_id`` (or
    ``table_id``), ``external_id``, ``title``, ``date`` and ``checksum``.
    """
    blocks_by_page = blocks_by_page or {}
    existing_tables = existing_tables or {}
    existing_records = existing_records or []
    checkpoint = checkpoint or Checkpoint(run_id=run_id)
    if run_id:
        checkpoint.run_id = run_id
    events: list[dict[str, Any]] = []
    _audit(events, "notion_import.plan_started", dry_run=config.dry_run, databases=len(databases))

    tables = [map_database(database, config) for database in databases]
    for table in tables:
        if table.action == "excluded":
            _audit(events, "notion_import.database_excluded",
                   database_id=table.database_id, reason=table.exclude_reason)
            continue
        existing = existing_tables.get(table.database_id)
        if existing:
            if table.action != "adopt":
                table.action = "adopt"
            table.existing_table_id = str(existing.get("table_id") or table.existing_table_id or "")
            table.schema_diff = diff_adopted_schema(table, list(existing.get("columns", [])))
            _audit(events, "notion_import.table_adopted",
                   database_id=table.database_id, table_id=table.existing_table_id,
                   schema_diff=table.schema_diff)

    known_page_ids = {
        str(page.get("id", ""))
        for table in tables if table.action != "excluded"
        for page in pages_by_database.get(table.database_id, [])
    }
    by_external: dict[tuple[str, str], dict[str, Any]] = {}
    by_title_date: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for existing in existing_records:
        scope = str(existing.get("database_id") or existing.get("table_id") or "")
        if existing.get("external_id"):
            by_external[(scope, str(existing["external_id"]))] = existing
        title = str(existing.get("title", "")).strip().casefold()
        date = str(existing.get("date", ""))[:10]
        if title and date:
            by_title_date.setdefault((scope, title, date), []).append(existing)

    records: list[RecordPlan] = []
    completed = set(checkpoint.completed_page_ids)
    for table in tables:
        if table.action == "excluded":
            continue
        pages = pages_by_database.get(table.database_id, [])
        if config.max_pages_per_database is not None:
            pages = pages[: config.max_pages_per_database]
        scopes = {table.database_id, table.existing_table_id or ""}
        for page in pages:
            record = convert_page(
                page, table, blocks_by_page.get(str(page.get("id", ""))),
                known_page_ids=known_page_ids, id_map=checkpoint.id_map,
            )
            if record.page_id in completed:
                record.action = "skipped_resume"
            else:
                match = next(
                    (by_external[(s, record.external_id)] for s in scopes
                     if (s, record.external_id) in by_external),
                    None,
                )
                if match is not None:
                    record.action = (
                        "unchanged" if match.get("checksum") == record.checksum else "update"
                    )
                elif record.title and record.match_date:
                    candidates = [
                        candidate
                        for scope in scopes
                        for candidate in by_title_date.get(
                            (scope, record.title.strip().casefold(), record.match_date), []
                        )
                    ]
                    if candidates:
                        record.action = "conflict"
                        record.conflict = {
                            "page_id": record.page_id,
                            "external_id": record.external_id,
                            "title": record.title,
                            "date": record.match_date,
                            "reason": "title+date matches existing record(s) "
                            "with no external id match",
                            "existing": [
                                {
                                    "external_id": c.get("external_id"),
                                    "title": c.get("title"),
                                    "date": c.get("date"),
                                }
                                for c in candidates
                            ],
                            "resolution": "stamp the existing record with this "
                            "external id to adopt "
                            "it, rename one side, or exclude the database; never auto-overwritten",
                        }
                        _audit(events, "notion_import.conflict",
                               database_id=table.database_id, page_id=record.page_id)
            records.append(record)
    _audit(events, "notion_import.plan_finished", records=len(records),
           conflicts=sum(r.action == "conflict" for r in records))
    return ImportPlan(tables=tables, records=records, audit_events=events,
                      checkpoint=checkpoint, dry_run=config.dry_run)
