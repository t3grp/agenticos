"""Dry-run a census file and print the mapping/counts/checksum report.

Usage: ``python -m app.services.notion_import.dry_run census.json``

The census is ``{"databases": [...], "pages": {database_id: [...]},
"blocks": {page_id: [...]}, "existing_tables": {...},
"existing_records": [...], "config": {...}}`` in Notion API shapes. This
entry point only plans: it has no write path, whatever the config says.
"""

import json
import sys
from pathlib import Path
from typing import Any

from app.services.notion_import.config import ImportConfig
from app.services.notion_import.planner import plan_import


def dry_run_report(census: dict[str, Any]) -> dict[str, Any]:
    raw_config = dict(census.get("config") or {})
    raw_config["dry_run"] = True
    raw_config["write_enabled"] = False
    if "exclude_database_ids" in raw_config:
        raw_config["exclude_database_ids"] = frozenset(raw_config["exclude_database_ids"])
    if "exclude_title_patterns" in raw_config:
        raw_config["exclude_title_patterns"] = tuple(raw_config["exclude_title_patterns"])
    config = ImportConfig(**raw_config)
    plan = plan_import(
        list(census.get("databases", [])),
        dict(census.get("pages", {})),
        dict(census.get("blocks", {})),
        config,
        existing_tables=dict(census.get("existing_tables", {})),
        existing_records=list(census.get("existing_records", [])),
        run_id=str(census.get("run_id", "dry-run")),
    )
    return plan.report()


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("usage: python -m app.services.notion_import.dry_run census.json", file=sys.stderr)
        return 2
    census = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    print(json.dumps(dry_run_report(census), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
