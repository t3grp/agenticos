"""Calendar layers (#3900): when a routine fires, and what a layer hides."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.permissions import AuthContext, Perm
from app.schemas.table_view import CalendarViewLayer
from app.services.virtual_tables import calendar as calendar_module
from app.services.virtual_tables.calendar import CalendarOperations, _fires, _Range
from app.services.virtual_tables.exceptions import InvalidRowPolicyError

pytestmark = pytest.mark.anyio

START = datetime(2026, 12, 1, 9, tzinfo=UTC)
WINDOW = _Range(start=START, end=START + timedelta(days=10))


def _trigger(**fields: object) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "next_fire_at": START,
            "one_shot": False,
            "ends_at": None,
            "schedule_kind": "interval",
            "interval_seconds": 86400,
            "cron_expression": None,
            "time_zone": "UTC",
        }
        | fields
    )


def _at(trigger: SimpleNamespace, window: _Range) -> list[datetime]:
    return _fires(trigger, window)[0]


def test_a_daily_routine_fires_each_day_of_the_window() -> None:
    assert len(_at(_trigger(), WINDOW)) == 10


def test_a_one_off_routine_due_before_the_window_shows_no_fire_in_it() -> None:
    assert _at(_trigger(one_shot=True, next_fire_at=START - timedelta(hours=1)), WINDOW) == []


def test_no_fire_is_shown_from_the_routines_end_on() -> None:
    """Codex on #3959: the fire that crosses `ends_at` was shown before the check."""
    ends = START + timedelta(days=2, hours=1)
    assert _at(_trigger(ends_at=ends), WINDOW) == [
        START,
        START + timedelta(days=1),
        START + timedelta(days=2),
    ]
    assert _at(_trigger(ends_at=START), WINDOW) == []


def test_a_routine_past_its_limit_says_fires_were_left_out() -> None:
    """Codex on #3959: an hourly routine over a week showed 62 of 168 fires as all."""
    from app.services.virtual_tables.calendar import MAX_FIRES_PER_ROUTINE

    hourly = _trigger(interval_seconds=3600)
    fires, more = _fires(hourly, _Range(start=START, end=START + timedelta(days=7)))
    assert len(fires) == MAX_FIRES_PER_ROUTINE and more
    # Exactly at the limit, or ended there, nothing was left out.
    fires, more = _fires(
        hourly, _Range(start=START, end=START + timedelta(hours=MAX_FIRES_PER_ROUTINE))
    )
    assert len(fires) == MAX_FIRES_PER_ROUTINE and not more
    assert _fires(_trigger(), WINDOW)[1] is False


def test_a_one_shot_fires_once() -> None:
    assert _at(_trigger(one_shot=True), WINDOW) == [START]


def test_a_window_ahead_starts_at_its_own_first_fire_without_walking_there(monkeypatch) -> None:
    """Codex on #3959: an every-minute routine walked 43,200 fires to reach a month ahead."""
    from app.core import cron

    later = _Range(start=START + timedelta(days=30, minutes=30), end=START + timedelta(days=31))
    walked = MagicMock(wraps=cron.schedule_next)
    monkeypatch.setattr(cron, "schedule_next", walked)

    every_minute = _at(
        _trigger(schedule_kind="cron", cron_expression="* * * * *", interval_seconds=None), later
    )
    assert every_minute[0] == later.start
    assert walked.call_count <= len(every_minute) + 1
    week_ahead = _Range(start=START + timedelta(days=30, hours=1), end=START + timedelta(days=33))
    assert _at(_trigger(), week_ahead) == [START + timedelta(days=day) for day in (31, 32)]
    assert _at(_trigger(), _Range(start=START + timedelta(days=3), end=WINDOW.end)) == [
        START + timedelta(days=day) for day in range(3, 10)
    ]


async def test_a_key_without_agents_view_reads_no_agent_runs_layer() -> None:
    """Codex on #3959: `tables:view` alone must not reveal agents through a calendar."""
    ctx = AuthContext(
        user_id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        role="owner",
        key_scopes=frozenset({Perm.TABLES_VIEW}),
    )
    operations = CalendarOperations.__new__(CalendarOperations)
    operations.db = MagicMock(side_effect=AssertionError("no query"))

    layer = await operations._runs_layer(ctx, WINDOW)

    assert (layer.kind, layer.available, layer.items) == ("agent_runs", False, [])


def test_what_is_on_screen_replaces_the_saved_filters_and_search() -> None:
    from app.schemas.table_view import TableViewConfig
    from app.services.virtual_tables.calendar import working
    from app.services.virtual_tables.exceptions import InvalidQueryError

    column = uuid.uuid4()
    saved = TableViewConfig.model_validate(
        {"filters": [{"column_id": str(column), "op": "is_null", "value": True}], "search": "acme"}
    )
    on_screen = f'[{{"column_id": "{column}", "op": "contains", "value": "x"}}]'

    assert working(saved, None, None) == saved
    narrowed = working(saved, on_screen, "")
    assert ([item.op for item in narrowed.filters], narrowed.search) == (["contains"], None)
    assert working(saved, "[]", "beta").filters == []
    with pytest.raises(InvalidQueryError, match="Not a list of record filters"):
        working(saved, '{"column_id": 1}', None)


@pytest.mark.security
@pytest.mark.parametrize("gone", [True, False], ids=["table-gone", "policy-unenforceable"])
async def test_a_view_layer_that_cannot_be_read_stays_hidden(monkeypatch, gone) -> None:
    """A layer the viewer may not read says so without naming what it holds."""
    org, view_id, table_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ctx = AuthContext(user_id=uuid.uuid4(), organization_id=org, role="member")
    bound = SimpleNamespace(
        config=SimpleNamespace(calendar=SimpleNamespace()),
        view=SimpleNamespace(kind="calendar"),
        table_id=table_id,
        columns=[],
    )
    operations = CalendarOperations.__new__(CalendarOperations)
    operations.db = MagicMock()
    operations.find_view = AsyncMock(return_value=bound)
    table = None if gone else SimpleNamespace(id=table_id, name="Orders", archived_at=None)
    monkeypatch.setattr(
        calendar_module.virtual_table_repo, "get_table", AsyncMock(return_value=table)
    )
    monkeypatch.setattr(
        calendar_module,
        "view_expression",
        AsyncMock(side_effect=InvalidRowPolicyError()),
    )

    layer = await operations._layer(
        ctx, CalendarViewLayer(view_id=view_id), WINDOW, own_view=uuid.uuid4()
    )

    assert (layer.key, layer.kind, layer.label, layer.available, layer.items) == (
        f"view:{view_id}",
        "view",
        "",
        False,
        [],
    )


@pytest.mark.security
async def test_a_task_board_whose_policy_cannot_be_enforced_shows_no_tasks(monkeypatch) -> None:
    org = uuid.uuid4()
    ctx = AuthContext(user_id=uuid.uuid4(), organization_id=org, role="member")
    board = SimpleNamespace(
        id=uuid.uuid4(),
        table_id=uuid.uuid4(),
        scope_kind="organization",
        scope_id=org,
        column_ids={},
        status_ids={},
    )
    table = SimpleNamespace(id=board.table_id, archived_at=None)
    operations = CalendarOperations.__new__(CalendarOperations)
    operations.db = MagicMock()
    operations._columns = AsyncMock(return_value=[])
    monkeypatch.setattr(calendar_module.task_repo, "boards", AsyncMock(return_value=[board]))
    monkeypatch.setattr(
        calendar_module.virtual_table_repo,
        "get_tables_by_ids",
        AsyncMock(return_value=[table]),
    )
    monkeypatch.setattr(
        calendar_module.group_repo, "member_group_ids", AsyncMock(return_value=set())
    )
    monkeypatch.setattr("app.services.task_access.board_allows", AsyncMock(return_value=True))
    monkeypatch.setattr(
        calendar_module,
        "view_expression",
        AsyncMock(side_effect=InvalidRowPolicyError()),
    )
    list_records = AsyncMock()
    monkeypatch.setattr(calendar_module.virtual_table_repo, "list_records", list_records)

    layer = await operations._tasks_layer(ctx, WINDOW)

    assert (layer.kind, layer.available, layer.capped, layer.items) == (
        "my_tasks",
        True,
        False,
        [],
    )
    list_records.assert_not_awaited()
