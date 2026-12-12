"""Execute a plan against a target, behind both write switches.

Slice 1 ships the guard, the ordering and the idempotency contract, not a
live wiring: the caller supplies a target adapter over
``VirtualTableService`` (``create_table`` with an operation key,
``upsert_record_cells`` keyed by the record's external id,
``update_record_body`` at the read revision) and an audit sink over
``app.core.audit.record_audit`` in the same transaction. Nothing here runs
against a live deployment in this slice, and a dry-run plan cannot be
executed at all.

Order: tables first (link columns need their target table), then records,
then relation cells resolved through the id map, then bodies. Conflicts and
unchanged/resumed records are skipped and reported, never overwritten.
Each finished record is checkpointed, so an interrupted run resumes where
it stopped instead of starting over.
"""

from collections.abc import Callable
from typing import Any, Protocol

from app.services.notion_import.config import ImportConfig
from app.services.notion_import.convert import RecordPlan
from app.services.notion_import.mapping import TablePlan
from app.services.notion_import.planner import Checkpoint, ImportPlan


class WriteRefused(RuntimeError):
    """The config does not permit writing; nothing was touched."""


class ImportTarget(Protocol):
    """What a VirtualTableService adapter must provide."""

    def create_table(self, plan: TablePlan, link_table_ids: dict[str, str]) -> str:
        """Create the table; return its id. Must be idempotent per database."""
        ...

    def upsert_record(self, table_id: str, plan: TablePlan, record: RecordPlan) -> str:
        """Create/update by ``record.external_id``; return the record id.

        Relation and people placeholders are excluded by the caller; the
        adapter resolves people emails to members and reports unmapped ones.
        """
        ...

    def set_links(
        self, table_id: str, record_id: str, links: dict[str, list[str]]
    ) -> list[str]:
        """Set link cells (column key -> target record ids); return warnings."""
        ...

    def set_body(self, table_id: str, record_id: str, markdown: str) -> None:
        """Replace the record body, honouring its current revision."""
        ...


def execute_plan(
    plan: ImportPlan,
    config: ImportConfig,
    target: ImportTarget,
    *,
    audit_sink: Callable[[dict[str, Any]], None] | None = None,
    checkpoint_path: str | None = None,
) -> dict[str, Any]:
    if plan.dry_run or not config.may_write:
        raise WriteRefused(
            "Writing requires a non-dry-run plan and write_enabled=True; "
            "dry-run is the default and writes nothing"
        )
    checkpoint: Checkpoint = plan.checkpoint
    table_ids: dict[str, str] = {}
    for table in plan.tables:
        if table.action == "excluded":
            continue
        if table.action == "adopt" and table.existing_table_id:
            table_ids[table.database_id] = table.existing_table_id
    for table in plan.tables:
        if table.action != "create":
            continue
        link_table_ids = {
            column.key: table_ids[column.link_target_database_id]
            for column in table.columns
            if column.column_type == "link"
            and column.link_target_database_id in table_ids
        }
        table_ids[table.database_id] = target.create_table(table, link_table_ids)
        if table.database_id not in checkpoint.completed_database_ids:
            checkpoint.completed_database_ids.append(table.database_id)

    written = skipped = 0
    warnings: list[str] = []
    link_columns = {
        table.database_id: {c.key for c in table.columns if c.column_type == "link"}
        for table in plan.tables
    }
    tables_by_id = {table.database_id: table for table in plan.tables}
    for record in plan.records:
        if record.action in ("conflict", "unchanged", "skipped_resume"):
            skipped += 1
            continue
        table = tables_by_id[record.database_id]
        table_id = table_ids[record.database_id]
        record_id = target.upsert_record(table_id, table, record)
        checkpoint.id_map[record.page_id] = record_id
        links: dict[str, list[str]] = {}
        for key in link_columns[record.database_id]:
            targets = record.values.get(key)
            if isinstance(targets, list):
                resolved = [checkpoint.id_map[t] for t in targets if t in checkpoint.id_map]
                dangling = [t for t in targets if t not in checkpoint.id_map]
                if dangling:
                    warnings.append(
                        f"{record.page_id}: {len(dangling)} relation target(s) unresolved"
                    )
                if resolved:
                    links[key] = resolved
        if links:
            warnings.extend(target.set_links(table_id, record_id, links))
        if record.body_markdown:
            target.set_body(table_id, record_id, record.body_markdown)
        if record.page_id not in checkpoint.completed_page_ids:
            checkpoint.completed_page_ids.append(record.page_id)
        if checkpoint_path:
            checkpoint.save(checkpoint_path)
        written += 1
        if audit_sink:
            audit_sink(
                {
                    "action": "notion_import.record_written",
                    "details": {
                        "database_id": record.database_id,
                        "page_id": record.page_id,
                        "external_id": record.external_id,
                        "checksum": record.checksum,
                    },
                }
            )
    return {"written": written, "skipped": skipped, "warnings": warnings,
            "table_ids": table_ids}
