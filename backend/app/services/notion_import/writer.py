"""Execute a plan against a target, behind both write switches.

Slice 1 ships the guard, the ordering and the idempotency contract, not a
live wiring: the caller supplies a target adapter over
``VirtualTableService`` (``create_table`` with an operation key,
``upsert_record_cells`` keyed by the record's external id,
``update_record_body`` at the read revision) and an audit sink over
``app.core.audit.record_audit`` in the same transaction. Nothing here runs
against a live deployment in this slice, and a dry-run plan cannot be
executed at all.

Order: tables first in link-dependency order (link columns need their
target table), then every record, then a mandatory link-resolution pass
that recreates each relation as an internal link cell through the id map,
then bodies. Resolving links inline while writing records leaves targets
that appear later in the plan dangling, so the pass runs only once every
record exists; whatever still cannot resolve is counted and reported,
never dumped into the record as source ids or URLs. Conflicts and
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
    warnings: list[str] = []
    pending = [t for t in plan.tables if t.action == "create"]
    while pending:
        ready = [
            t for t in pending
            if all(
                c.link_target_database_id in table_ids
                or c.link_target_database_id == t.database_id
                or c.link_target_database_id not in {x.database_id for x in plan.tables}
                for c in t.columns if c.column_type == "link"
            )
        ]
        if not ready:  # link cycle: create the rest; adapter reports unwired columns
            ready = pending
            warnings.append("link cycle between tables; some link columns may need rewiring")
        for table in ready:
            link_table_ids = {
                column.key: table_ids[column.link_target_database_id]
                for column in table.columns
                if column.column_type == "link"
                and column.link_target_database_id in table_ids
            }
            table_ids[table.database_id] = target.create_table(table, link_table_ids)
            if table.database_id not in checkpoint.completed_database_ids:
                checkpoint.completed_database_ids.append(table.database_id)
            pending.remove(table)

    written = skipped = 0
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
    # Mandatory internal link-resolution pass: every relation becomes a link
    # cell to the imported record. Runs for written records and for skipped
    # ones already in the id map (their targets may be new in this run).
    links_set = links_unresolved = links_overflow = 0
    for record in plan.records:
        if record.action == "conflict" or record.page_id not in checkpoint.id_map:
            continue
        links: dict[str, list[str]] = {}
        for key in link_columns[record.database_id]:
            targets = record.values.get(key)
            if not isinstance(targets, list):
                continue
            resolved = [checkpoint.id_map[t] for t in targets if t in checkpoint.id_map]
            dangling = [t for t in targets if t not in checkpoint.id_map]
            if dangling:
                links_unresolved += len(dangling)
                warnings.append(
                    f"{record.page_id}: {len(dangling)} relation target(s) unresolved"
                )
            if len(resolved) > 100:  # link cell cap; reverse side carries the rest
                links_overflow += len(resolved) - 100
                warnings.append(
                    f"{record.page_id}: {len(resolved)} links exceed the 100-link "
                    "cell cap; first 100 set, remainder reachable from the reverse side"
                )
                resolved = resolved[:100]
            if resolved:
                links[key] = resolved
        if links:
            warnings.extend(
                target.set_links(
                    table_ids[record.database_id], checkpoint.id_map[record.page_id], links
                )
            )
            links_set += sum(len(v) for v in links.values())
    if checkpoint_path:
        checkpoint.save(checkpoint_path)
    return {"written": written, "skipped": skipped, "warnings": warnings,
            "table_ids": table_ids, "links_set": links_set,
            "links_unresolved": links_unresolved, "links_overflow": links_overflow}
