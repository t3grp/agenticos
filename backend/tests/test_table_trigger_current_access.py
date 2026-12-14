"""Table trigger admissions recheck the current row and protect old snapshots."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.permissions import AuthContext
from app.db.models.virtual_table_trigger import AdmissionReason, AdmissionStatus
from app.repositories import resource_grant_repo, virtual_table_repo, virtual_table_trigger
from app.schemas.virtual_table import ColumnDef, RowPolicy
from app.services.virtual_tables.triggers import TableTriggerConsumer, _Happened

pytestmark = pytest.mark.anyio


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    current_values: dict[str, object] | None,
    values: dict[str, object],
    before: dict[str, object] | None = None,
    row_policy: dict[str, object] | None = None,
    event_name: str = "updated",
    unrestricted: bool = False,
):
    table_id, org_id, user_id, other_id = uuid4(), uuid4(), uuid4(), uuid4()
    record_id, trigger_id = uuid4(), uuid4()
    assignee = ColumnDef(id=uuid4(), label="Assignee", type="user")
    policy = (
        None
        if unrestricted
        else row_policy
        or RowPolicy(
            rule="assignee", view_column_id=assignee.id, edit_column_id=assignee.id
        ).model_dump(mode="json")
    )
    table = SimpleNamespace(
        id=table_id,
        organization_id=org_id,
        owner_user_id=other_id,
        row_policy=policy,
        schema_version=1,
    )
    trigger = SimpleNamespace(
        id=trigger_id,
        revision=1,
        organization_id=org_id,
        activated_at=datetime(2026, 1, 1, tzinfo=UTC),
        watched_column_ids=[],
        filters=[],
        node_instance_id=uuid4(),
        table_id=table_id,
    )
    event = SimpleNamespace(
        id=uuid4(),
        organization_id=org_id,
        table_id=table_id,
        record_id=record_id,
        created_at=datetime(2026, 6, 1, tzinfo=UTC),
        event_type=f"table.record.{event_name}",
        payload={},
    )
    snapshot = _Happened(
        event=event_name,
        values=values,
        before=before,
        author_id=user_id,
    )
    ctx = AuthContext(user_id=user_id, organization_id=org_id, role="member")
    consumer = TableTriggerConsumer(MagicMock())
    admitted = AsyncMock()
    current = None if current_values is None else SimpleNamespace(values=current_values)
    current_read = AsyncMock(return_value=current)
    monkeypatch.setattr(virtual_table_repo, "get_table", AsyncMock(return_value=table))
    monkeypatch.setattr(virtual_table_repo, "get_record", current_read)
    monkeypatch.setattr(virtual_table_trigger, "add_admission", admitted)
    grants = AsyncMock(return_value={})
    monkeypatch.setattr(resource_grant_repo, "record_levels", grants)
    monkeypatch.setattr(
        TableTriggerConsumer, "_columns", AsyncMock(return_value={assignee.id: assignee})
    )
    monkeypatch.setattr(
        TableTriggerConsumer,
        "_fire_context",
        AsyncMock(return_value=(ctx, SimpleNamespace(), SimpleNamespace())),
    )
    run_id, entry_id = uuid4(), uuid4()
    consumer.runs = MagicMock()
    consumer.runs.admit_pinned = AsyncMock(return_value=(SimpleNamespace(id=run_id), entry_id))
    return SimpleNamespace(
        consumer=consumer,
        trigger=trigger,
        event=event,
        snapshot=snapshot,
        table=table,
        column=assignee,
        ctx=ctx,
        user_id=user_id,
        other_id=other_id,
        current_read=current_read,
        grants=grants,
        admitted=admitted,
        run_id=run_id,
        entry_id=entry_id,
    )


@pytest.mark.security
async def test_delayed_event_is_filtered_after_current_assignee_changes(monkeypatch):
    setup = _setup(
        monkeypatch,
        current_values={},
        values={},
        event_name="created",
    )
    key = str(setup.column.id)
    setup.snapshot.values[key] = str(setup.user_id)
    setup.current_read.return_value = SimpleNamespace(values={key: str(setup.other_id)})

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) is None

    setup.current_read.assert_awaited_once_with(
        setup.consumer.db,
        setup.event.record_id,
        table_id=setup.trigger.table_id,
        organization_id=setup.trigger.organization_id,
        refresh=True,
    )
    setup.consumer.runs.admit_pinned.assert_not_awaited()
    assert setup.admitted.await_args.kwargs["status"] == AdmissionStatus.FILTERED.value
    assert setup.admitted.await_args.kwargs["reason"] == AdmissionReason.ROW_POLICY.value


@pytest.mark.security
async def test_revoked_row_grant_filters_a_delayed_event(monkeypatch):
    policy = RowPolicy(rule="grants").model_dump(mode="json")
    setup = _setup(
        monkeypatch,
        current_values={},
        values={},
        row_policy=policy,
        event_name="created",
    )

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) is None

    setup.consumer.runs.admit_pinned.assert_not_awaited()
    assert setup.admitted.await_args.kwargs["reason"] == AdmissionReason.ROW_POLICY.value
    setup.grants.assert_awaited_once_with(
        setup.consumer.db,
        organization_id=setup.trigger.organization_id,
        subject_user_id=setup.user_id,
        record_ids=[setup.event.record_id],
    )


@pytest.mark.security
async def test_hidden_before_snapshot_is_omitted_without_blocking_visible_update(monkeypatch):
    setup = _setup(
        monkeypatch,
        current_values={},
        values={},
        before={},
    )
    key = str(setup.column.id)
    setup.current_read.return_value = SimpleNamespace(values={key: str(setup.user_id)})
    setup.snapshot.values[key] = str(setup.user_id)
    setup.snapshot.before[key] = str(setup.other_id)

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) == (
        setup.run_id,
        setup.entry_id,
    )

    payload = setup.consumer.runs.admit_pinned.await_args.kwargs["run_input"]
    assert payload["values"][key] == str(setup.user_id)
    assert payload["before"] is None
    assert payload["changed"] == ["Assignee"]


@pytest.mark.security
async def test_deleted_row_is_fail_closed_for_row_restricted_publisher(monkeypatch):
    setup = _setup(
        monkeypatch,
        current_values=None,
        values={},
        before={},
        event_name="deleted",
    )
    key = str(setup.column.id)
    setup.snapshot.values[key] = str(setup.user_id)
    setup.snapshot.before[key] = str(setup.user_id)

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) is None

    setup.consumer.runs.admit_pinned.assert_not_awaited()
    assert setup.admitted.await_args.kwargs["status"] == AdmissionStatus.FILTERED.value
    assert setup.admitted.await_args.kwargs["reason"] == AdmissionReason.ROW_POLICY.value


async def test_deleted_row_keeps_snapshot_for_unrestricted_publisher(monkeypatch):
    setup = _setup(
        monkeypatch,
        current_values=None,
        values={"archived-column": "old"},
        before={"archived-column": "old"},
        event_name="deleted",
        unrestricted=True,
    )

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) == (
        setup.run_id,
        setup.entry_id,
    )

    payload = setup.consumer.runs.admit_pinned.await_args.kwargs["run_input"]
    assert payload["event"] == "deleted"
    assert payload["before"] == {"archived-column": "old"}


@pytest.mark.security
@pytest.mark.parametrize(
    ("current_values", "event_name"),
    [(None, "deleted"), ({}, "created")],
    ids=["deleted-row", "present-row"],
)
async def test_invalid_policy_fails_closed_for_missing_or_present_row(
    monkeypatch, current_values, event_name
):
    setup = _setup(
        monkeypatch,
        current_values=current_values,
        values={},
        before={} if event_name == "deleted" else None,
        row_policy={"rule": "unknown"},
        event_name=event_name,
    )

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) is None

    setup.consumer.runs.admit_pinned.assert_not_awaited()
    assert setup.admitted.await_args.kwargs["status"] == AdmissionStatus.FILTERED.value
    assert setup.admitted.await_args.kwargs["reason"] == AdmissionReason.ROW_POLICY.value


@pytest.mark.security
async def test_a_historical_snapshot_the_publisher_cannot_see_is_filtered(monkeypatch):
    """The row is theirs now; the event's snapshot was somebody else's."""
    setup = _setup(monkeypatch, current_values={}, values={}, before={})
    key = str(setup.column.id)
    setup.current_read.return_value = SimpleNamespace(values={key: str(setup.user_id)})
    setup.snapshot.values[key] = str(setup.other_id)
    setup.snapshot.before[key] = str(setup.other_id)

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) is None

    setup.consumer.runs.admit_pinned.assert_not_awaited()
    assert setup.admitted.await_args.kwargs["status"] == AdmissionStatus.FILTERED.value
    assert setup.admitted.await_args.kwargs["reason"] == AdmissionReason.ROW_POLICY.value


async def test_a_before_snapshot_equal_to_the_current_row_keeps_its_visibility(monkeypatch):
    setup = _setup(monkeypatch, current_values={}, values={}, before={})
    key = str(setup.column.id)
    current = {key: str(setup.user_id), "note": "old"}
    setup.current_read.return_value = SimpleNamespace(values=dict(current))
    setup.snapshot.before.update(current)
    setup.snapshot.values.update({key: str(setup.user_id), "note": "new"})

    assert await setup.consumer._decide(setup.trigger, setup.event, setup.snapshot, None) == (
        setup.run_id,
        setup.entry_id,
    )

    payload = setup.consumer.runs.admit_pinned.await_args.kwargs["run_input"]
    assert payload["before"] == current
    assert payload["values"]["note"] == "new"
