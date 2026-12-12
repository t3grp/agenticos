"""Generic Notion -> Virtual Tables importer (issue #455, slice 1).

Planning core only: config by secret reference, schema mapping, row/body
conversion, dedupe/conflict detection against existing target data,
checkpoint/resume, a read-only Notion client with backoff, and a guarded
writer contract. Dry-run is the default; no live Notion or target writes
happen in this slice. See ``mapping.py`` for the property mapping table and
``planner.py`` for the existing-data rules.
"""

from app.services.notion_import.client import BackoffPolicy, NotionApiError, NotionClient
from app.services.notion_import.config import ConfigError, ImportConfig
from app.services.notion_import.convert import RecordPlan, convert_page
from app.services.notion_import.mapping import ColumnPlan, TablePlan, map_database
from app.services.notion_import.planner import Checkpoint, ImportPlan, plan_import
from app.services.notion_import.writer import ImportTarget, WriteRefused, execute_plan

__all__ = [
    "BackoffPolicy",
    "Checkpoint",
    "ColumnPlan",
    "ConfigError",
    "ImportConfig",
    "ImportPlan",
    "ImportTarget",
    "NotionApiError",
    "NotionClient",
    "RecordPlan",
    "TablePlan",
    "WriteRefused",
    "convert_page",
    "execute_plan",
    "map_database",
    "plan_import",
]
