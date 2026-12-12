"""Notion importer slice 1: planning, dedupe, conflicts, guards (synthetic data only)."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.services.notion_import import (
    Checkpoint,
    ConfigError,
    ImportConfig,
    NotionClient,
    WriteRefused,
    execute_plan,
    map_database,
    plan_import,
)
from app.services.notion_import.blocks import blocks_to_markdown
from app.services.notion_import.dry_run import dry_run_report

FIXTURE = Path(__file__).parent / "fixtures" / "notion_import_census.json"


def census() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def planned(**overrides: Any) -> Any:
    data = census()
    config = ImportConfig(token_env_name="NOTION_IMPORT_TOKEN", **overrides)
    return plan_import(
        data["databases"], data["pages"], data["blocks"], config,
        existing_tables=data["existing_tables"], existing_records=data["existing_records"],
        run_id="test",
    )


def test_config_refuses_token_values_and_defaults_to_dry_run() -> None:
    assert ImportConfig().dry_run and not ImportConfig().may_write
    with pytest.raises(ConfigError):
        ImportConfig(token_env_name="secret_" + "x" * 20)
    with pytest.raises(ConfigError):
        ImportConfig(token_vault_ref="vault/notion", token_env_name="NOTION_TOKEN")
    with pytest.raises(ConfigError):
        ImportConfig(token_env_name="not an env name")
    config = ImportConfig(token_vault_ref="vault/notion-import")
    assert config.resolve_token(lambda ref: "resolved") == "resolved"
    with pytest.raises(ConfigError):
        config.resolve_token()


def test_secrets_database_and_credential_property_are_excluded() -> None:
    plan = planned()
    by_id = {table.database_id: table for table in plan.tables}
    assert by_id["db-secrets"].action == "excluded"
    assert "exclude pattern" in (by_id["db-secrets"].exclude_reason or "")
    skipped = by_id["db-projects"].skipped_properties
    assert [s["label"] for s in skipped] == ["API Key"]
    report = json.dumps(plan.report())
    assert "must-never-appear" not in report
    assert all("must-never-appear" not in str(r.values) for r in plan.records)


def test_mapping_and_conversion_cover_types() -> None:
    plan = planned()
    projects = next(t for t in plan.tables if t.database_id == "db-projects")
    types = {c.label: c.column_type for c in projects.columns}
    assert types["Name"] == "text"
    assert types["Status"] == "single_select"
    assert types["Due"] == "datetime" and types["Due end"] == "datetime"
    assert types["Owner"] == "multi_user"
    assert types["Score"] == "long_text"  # formula snapshot
    assert types["Source created"] == "datetime"
    record = next(r for r in plan.records if r.page_id == "page-alpha")
    assert record.external_id == "notion:page-alpha"
    assert record.values["p-owner"] == ["ada@example.com"]
    assert record.values["p-due"] == "2026-02-01T00:00:00Z"
    assert record.values["p-due__end"] == "2026-02-03T00:00:00Z"
    assert record.values["p-score"] == "42"
    assert record.checksum == record.checksum and len(record.checksum) == 64


def test_existing_table_adopted_and_title_date_conflict_never_overwrites() -> None:
    plan = planned()
    notes = next(t for t in plan.tables if t.database_id == "db-notes")
    assert notes.action == "adopt"
    assert notes.existing_table_id == "table-notes-existing"
    assert notes.schema_diff is not None
    assert "Legacy field" in notes.schema_diff["extra_in_existing"]
    assert any("Held" in item for item in notes.schema_diff["type_mismatch"])
    record = next(r for r in plan.records if r.page_id == "page-note-1")
    assert record.action == "conflict"
    assert record.conflict and "never auto-overwritten" in record.conflict["resolution"]
    assert any("not in the import census" in w for w in record.warnings)  # dangling relation
    assert record.attachments and record.attachments[0]["name"] == "agenda.pdf"
    assert "Unsupported block" in record.body_markdown
    assert "## Decisions" in record.body_markdown


def test_external_id_dedupe_unchanged_and_update() -> None:
    first = planned()
    alpha = next(r for r in first.records if r.page_id == "page-alpha")
    data = census()
    existing = [{
        "database_id": "db-projects", "external_id": "notion:page-alpha",
        "title": "Alpha launch", "date": "2026-02-01", "checksum": alpha.checksum,
    }]
    config = ImportConfig()
    again = plan_import(data["databases"], data["pages"], data["blocks"], config,
                        existing_records=existing)
    assert next(r for r in again.records if r.page_id == "page-alpha").action == "unchanged"
    existing[0]["checksum"] = "0" * 64
    changed = plan_import(data["databases"], data["pages"], data["blocks"], config,
                          existing_records=existing)
    assert next(r for r in changed.records if r.page_id == "page-alpha").action == "update"


def test_checkpoint_resume_skips_completed_and_round_trips(tmp_path: Path) -> None:
    checkpoint = Checkpoint(run_id="r1", completed_page_ids=["page-alpha"],
                            id_map={"page-alpha": "record-1"})
    path = tmp_path / "checkpoint.json"
    checkpoint.save(path)
    loaded = Checkpoint.load(path)
    assert loaded.completed_page_ids == ["page-alpha"]
    data = census()
    plan = plan_import(data["databases"], data["pages"], data["blocks"], ImportConfig(),
                       checkpoint=loaded)
    assert next(r for r in plan.records if r.page_id == "page-alpha").action == "skipped_resume"


def test_blocks_rewrite_known_links_and_report_broken() -> None:
    blocks = [{
        "id": "b1", "type": "paragraph",
        "paragraph": {"rich_text": [
            {"plain_text": "See ", },
            {"plain_text": "Alpha", "mention": {"page": {"id": "page-alpha"}}},
            {"plain_text": " and ", },
            {"plain_text": "Ghost", "mention": {"page": {"id": "page-ghost"}}},
        ]},
    }]
    result = blocks_to_markdown(blocks, {"page-alpha": "record://alpha"})
    assert "[Alpha](record://alpha)" in result.markdown
    assert result.broken_links == ["page-ghost"]


def test_client_paginates_and_backs_off_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTION_IMPORT_TOKEN", "test-token-value")
    calls: list[str] = []
    sleeps: list[float] = []
    responses = [
        (429, {"Retry-After": "2"}, {"code": "rate_limited"}),
        (200, {}, {"results": [{"id": "db-1"}], "has_more": True, "next_cursor": "c2"}),
        (200, {}, {"results": [{"id": "db-2"}], "has_more": False}),
    ]

    def transport(method: str, url: str, headers: dict[str, str],
                  body: dict[str, Any] | None) -> tuple[int, dict[str, str], dict[str, Any]]:
        calls.append(url)
        assert headers["Authorization"].startswith("Bearer ")
        return responses.pop(0)

    client = NotionClient(
        ImportConfig(token_env_name="NOTION_IMPORT_TOKEN"),
        transport=transport, sleep=sleeps.append,
    )
    assert [db["id"] for db in client.search_databases()] == ["db-1", "db-2"]
    assert sleeps == [2.0]
    assert len(calls) == 3


def test_writer_refuses_dry_run_and_writes_idempotently_to_fake() -> None:
    plan = planned()
    with pytest.raises(WriteRefused):
        execute_plan(plan, ImportConfig(), target=None)  # type: ignore[arg-type]

    class FakeTarget:
        def __init__(self) -> None:
            self.tables: dict[str, str] = {}
            self.records: dict[str, str] = {}
            self.bodies: dict[str, str] = {}

        def create_table(self, table: Any, link_table_ids: dict[str, str]) -> str:
            return self.tables.setdefault(table.database_id, f"table-{table.database_id}")

        def upsert_record(self, table_id: str, table: Any, record: Any) -> str:
            return self.records.setdefault(record.external_id, f"record-{record.page_id}")

        def set_links(self, table_id: str, record_id: str,
                      links: dict[str, list[str]]) -> list[str]:
            return []

        def set_body(self, table_id: str, record_id: str, markdown: str) -> None:
            self.bodies[record_id] = markdown

    write_plan = planned(dry_run=False, write_enabled=True)
    assert write_plan.dry_run is False
    target = FakeTarget()
    audit: list[dict[str, Any]] = []
    result = execute_plan(
        write_plan, ImportConfig(dry_run=False, write_enabled=True), target,
        audit_sink=audit.append,
    )
    assert result["written"] == 1  # the conflicted note is skipped, never overwritten
    assert result["skipped"] == 1
    assert audit and audit[0]["action"] == "notion_import.record_written"
    assert write_plan.checkpoint.completed_page_ids == ["page-alpha"]


def test_dry_run_report_counts_and_explicit_exclude() -> None:
    report = dry_run_report(census())
    assert report["dry_run"] is True
    assert report["totals"]["excluded_databases"] == 1
    assert report["totals"]["adopted_tables"] == 1
    assert report["totals"]["conflicts"] == 1
    config = ImportConfig(exclude_database_ids=frozenset({"db-projects"}))
    table = map_database(census()["databases"][0], config)
    assert table.action == "excluded" and table.exclude_reason == "explicit exclude list"


def test_provenance_hidden_and_no_source_url_column() -> None:
    plan = planned()
    for table in plan.tables:
        labels = [c.label for c in table.columns]
        assert "Source URL" not in labels
        for column in table.columns:
            if column.notion_type == "provenance":
                assert column.hidden
                assert column.as_column_input()["archived"] is True
    assert all("__source_url" not in r.values for r in plan.records)


def test_link_pass_resolves_forward_relations_internally() -> None:
    databases = [
        {"id": "db-projects", "title": [{"plain_text": "Projects"}], "properties": {
            "Name": {"id": "p-title", "name": "Name", "type": "title", "title": {}},
            "Tasks": {"id": "p-tasks", "name": "Tasks", "type": "relation",
                      "relation": {"database_id": "db-tasks"}},
        }},
        {"id": "db-tasks", "title": [{"plain_text": "Tasks"}], "properties": {
            "Name": {"id": "t-title", "name": "Name", "type": "title", "title": {}},
        }},
    ]
    pages = {
        "db-projects": [{"id": "page-proj", "url": "https://example.invalid/proj",
                         "properties": {
                             "Name": {"id": "p-title", "type": "title",
                                      "title": [{"plain_text": "Proj"}]},
                             "Tasks": {"id": "p-tasks", "type": "relation",
                                       "relation": [{"id": "page-task"}]},
                         }}],
        "db-tasks": [{"id": "page-task", "properties": {
            "Name": {"id": "t-title", "type": "title",
                     "title": [{"plain_text": "Task"}]},
        }}],
    }
    config = ImportConfig(dry_run=False, write_enabled=True)
    plan = plan_import(databases, pages, {}, config, run_id="links")

    class FakeTarget:
        def __init__(self) -> None:
            self.links: dict[str, dict[str, list[str]]] = {}
            self.created: list[str] = []

        def create_table(self, table: Any, link_table_ids: dict[str, str]) -> str:
            self.created.append(table.database_id)
            if table.database_id == "db-projects":
                # dependency order: Tasks table exists before Projects links to it
                assert link_table_ids == {"p-tasks": "table-db-tasks"}
            return f"table-{table.database_id}"

        def upsert_record(self, table_id: str, table: Any, record: Any) -> str:
            return f"record-{record.page_id}"

        def set_links(self, table_id: str, record_id: str,
                      links: dict[str, list[str]]) -> list[str]:
            self.links[record_id] = links
            return []

        def set_body(self, table_id: str, record_id: str, markdown: str) -> None:
            pass

    target = FakeTarget()
    result = execute_plan(plan, config, target)
    assert target.created == ["db-tasks", "db-projects"]
    # project written before its task target existed in plan order, yet the
    # mandatory link pass recreates the relation as an internal link
    assert target.links == {"record-page-proj": {"p-tasks": ["record-page-task"]}}
    assert result["links_set"] == 1
    assert result["links_unresolved"] == 0
