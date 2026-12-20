"""The deterministic check gate before a scheduled routine fire (#552).

Exit 0 fires with bounded stdout in the prompt; non-zero skips the
occurrence as designed; a timeout or error skips fail-closed and counts
toward auto-stop. The check runs in the agent's sandbox workspace with
no vault secrets injected.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import BadRequestError
from app.db.models.agent_run import RunStatus
from app.db.models.agent_trigger import TriggerDeliveryStatus
from app.schemas.agent_trigger import TriggerCreate, TriggerUpdate
from app.schemas.local_target import LocalTarget
from app.services import agent_trigger as module
from app.services import routine_check
from app.services.agent_trigger import AnswerDelivery
from app.services.routine_check import CheckOutcome, RoutineCheckGate
from tests.test_agent_triggers import _ctx, _service, _trigger

pytestmark = pytest.mark.anyio


def test_check_command_schema_rules() -> None:
    created = TriggerCreate(
        prompt="summarise",
        schedule_kind="interval",
        interval_seconds=300,
        check_command="  test -f report.csv  ",
    )
    assert created.check_command == "test -f report.csv"
    assert created.check_timeout_seconds == 30

    blank = TriggerCreate(
        prompt="summarise",
        schedule_kind="interval",
        interval_seconds=300,
        check_command="   ",
    )
    assert blank.check_command is None

    with pytest.raises(PydanticValidationError, match="only valid for a schedule"):
        TriggerCreate(
            prompt="summarise",
            trigger_type="event",
            event_source="webhook",
            event_secret="x" * 32,
            check_command="true",
        )
    with pytest.raises(PydanticValidationError):
        TriggerCreate(
            prompt="summarise",
            schedule_kind="interval",
            interval_seconds=300,
            check_timeout_seconds=301,
        )
    assert TriggerUpdate(check_command="  ").check_command is None
    with pytest.raises(PydanticValidationError, match="cannot be set to null"):
        TriggerUpdate(check_timeout_seconds=None)


def _gate(monkeypatch, *, run_result=None, run_error=None, config=None, opened="default"):
    gate = RoutineCheckGate(MagicMock())
    spec = MagicMock()
    gate.agents = MagicMock()
    gate.agents.get_runnable_spec = AsyncMock(return_value=(MagicMock(), spec, uuid.uuid4()))
    gate.agents.get_pinned_spec = AsyncMock(return_value=(MagicMock(), spec, uuid.uuid4()))
    monkeypatch.setattr(
        routine_check,
        "sandbox_config",
        lambda _spec: (
            config
            if config is not None
            else SimpleNamespace(backend="service", include_execute=True)
        ),
    )
    workspace = MagicMock()
    workspace.run = AsyncMock(side_effect=run_error, return_value=run_result)
    open_workspace = SimpleNamespace(workspace=workspace)
    gate.workspaces = MagicMock()
    gate.workspaces.open = AsyncMock(return_value=open_workspace if opened == "default" else opened)
    gate.workspaces.open_project = AsyncMock(return_value=open_workspace)
    gate.workspaces.close = AsyncMock(return_value=None)
    return gate, workspace


def _check_trigger(**overrides):
    defaults = {
        "check_command": "check.sh",
        "check_timeout_seconds": 30,
        "local_target": None,
        "project_id": None,
        "pinned_version_id": None,
        "environment_id": None,
    }
    defaults.update(overrides)
    return _trigger(**defaults)


async def test_check_passes_and_bounds_stdout(monkeypatch) -> None:
    result = SimpleNamespace(exit_code=0, stdout="x" * 5000, stderr="")
    gate, workspace = _gate(monkeypatch, run_result=result)
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.status == "passed"
    assert len(outcome.stdout) == 4000
    assert len(outcome.output_excerpt or "") == 4000
    # No vault secrets: the environment handed to the shell is empty.
    assert workspace.run.await_args.kwargs["env"] == {}
    assert workspace.run.await_args.kwargs["shell"] is True
    assert workspace.run.await_args.kwargs["timeout"] == 30
    gate.workspaces.close.assert_awaited_once()


async def test_check_nonzero_skips_with_excerpt(monkeypatch) -> None:
    result = SimpleNamespace(exit_code=3, stdout="nothing new", stderr="quiet")
    gate, _workspace = _gate(monkeypatch, run_result=result)
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.status == "skipped_by_check"
    assert outcome.output_excerpt == "nothing new\nquiet"
    assert outcome.stdout == ""


async def test_check_nonzero_without_output_names_the_exit(monkeypatch) -> None:
    result = SimpleNamespace(exit_code=1, stdout="", stderr="")
    gate, _workspace = _gate(monkeypatch, run_result=result)
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.output_excerpt == "Check command exited 1."


async def test_check_timeout_and_error_fail_closed(monkeypatch) -> None:
    gate, _workspace = _gate(monkeypatch, run_error=TimeoutError())
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.status == "timeout"

    gate, _workspace = _gate(monkeypatch, run_error=RuntimeError("host down"))
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.status == "error"
    gate.workspaces.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("overrides", "config"),
    [
        ({"check_command": None}, None),
        ({"local_target": {"folder": "/home/user/work"}}, None),
        ({}, SimpleNamespace(backend="state", include_execute=True)),
        ({}, SimpleNamespace(backend="service", include_execute=False)),
    ],
)
async def test_check_without_a_shell_is_an_error(monkeypatch, overrides, config) -> None:
    gate, workspace = _gate(monkeypatch, config=config)
    outcome = await gate.run(
        _ctx(),
        _check_trigger(**overrides),
        conversation_id=uuid.uuid4(),
        activation_id=uuid.uuid4(),
    )
    assert outcome.status == "error"
    workspace.run.assert_not_awaited()


async def test_check_without_the_sandbox_capability_is_an_error(monkeypatch) -> None:
    gate, workspace = _gate(monkeypatch)
    monkeypatch.setattr(routine_check, "sandbox_config", lambda _spec: None)
    outcome = await gate.run(
        _ctx(),
        _check_trigger(),
        conversation_id=uuid.uuid4(),
        activation_id=uuid.uuid4(),
    )
    assert outcome.status == "error"
    assert "Sandbox capability" in (outcome.output_excerpt or "")
    workspace.run.assert_not_awaited()
    gate.workspaces.open.assert_not_awaited()


async def test_check_uses_pinned_spec_and_project_workspace(monkeypatch) -> None:
    result = SimpleNamespace(exit_code=0, stdout="ok", stderr="")
    gate, _workspace = _gate(monkeypatch, run_result=result)
    pinned = uuid.uuid4()
    outcome = await gate.run(
        _ctx(),
        _check_trigger(pinned_version_id=pinned),
        conversation_id=uuid.uuid4(),
        activation_id=uuid.uuid4(),
    )
    assert outcome.passed
    gate.agents.get_pinned_spec.assert_awaited_once()

    project_id = uuid.uuid4()
    project = SimpleNamespace(id=project_id, backend="service")
    monkeypatch.setattr(routine_check.project_repo, "get", AsyncMock(return_value=project))
    outcome = await gate.run(
        _ctx(),
        _check_trigger(project_id=project_id),
        conversation_id=uuid.uuid4(),
        activation_id=uuid.uuid4(),
    )
    assert outcome.passed
    gate.workspaces.open_project.assert_awaited_once()

    monkeypatch.setattr(
        routine_check.project_repo,
        "get",
        AsyncMock(return_value=SimpleNamespace(id=project_id, backend="state")),
    )
    outcome = await gate.run(
        _ctx(),
        _check_trigger(project_id=project_id),
        conversation_id=uuid.uuid4(),
        activation_id=uuid.uuid4(),
    )
    assert outcome.status == "error"

    monkeypatch.setattr(routine_check.project_repo, "get", AsyncMock(return_value=None))
    outcome = await gate.run(
        _ctx(),
        _check_trigger(project_id=project_id),
        conversation_id=uuid.uuid4(),
        activation_id=uuid.uuid4(),
    )
    assert outcome.status == "error"


async def test_check_open_returning_nothing_is_an_error(monkeypatch) -> None:
    gate, _workspace = _gate(monkeypatch, opened=None)
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.status == "error"


async def test_check_close_failure_does_not_block_a_pass(monkeypatch) -> None:
    result = SimpleNamespace(exit_code=0, stdout="ok", stderr="")
    gate, _workspace = _gate(monkeypatch, run_result=result)
    gate.workspaces.close = AsyncMock(return_value=MagicMock())
    outcome = await gate.run(
        _ctx(), _check_trigger(), conversation_id=uuid.uuid4(), activation_id=uuid.uuid4()
    )
    assert outcome.passed


def _fire_service(monkeypatch, outcome: CheckOutcome):
    service = _service()
    service._stop_for_monthly_budget = AsyncMock(return_value=False)
    # The fire resolves its creator through PrincipalService now; the old
    # `_creator_context` stub no longer sits on that path.
    monkeypatch.setattr(module.PrincipalService, "for_trigger_fire", AsyncMock(return_value=_ctx()))
    service._run_log = AsyncMock(return_value=uuid.uuid4())
    service.checks = MagicMock()
    service.checks.run = AsyncMock(return_value=outcome)
    monkeypatch.setattr(module.device_wait_repo, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "follow_signed_in_session", AsyncMock())
    return service


async def test_fire_passing_check_appends_stdout_to_prompt(monkeypatch) -> None:
    from app.services.agent_runner import AgentRunnerService

    outcome = CheckOutcome(status="passed", output_excerpt="2 new files", stdout="2 new files")
    service = _fire_service(monkeypatch, outcome)
    trigger = _check_trigger(one_shot=False, conversation_mode="continue")
    run = MagicMock(
        id=uuid.uuid4(),
        status=RunStatus.COMPLETED.value,
        ended_at=datetime.now(UTC),
        started_at=datetime.now(UTC),
    )
    execute = AsyncMock(return_value=("done", run))
    monkeypatch.setattr(AgentRunnerService, "execute", execute)
    monkeypatch.setattr(module.agent_trigger_repo, "get_by_id", AsyncMock(return_value=trigger))
    service._deliver = AsyncMock(return_value=AnswerDelivery(TriggerDeliveryStatus.DELIVERED))
    monkeypatch.setattr(module.NotificationService, "routine_finished", AsyncMock())
    monkeypatch.setattr(module.OutcomeService, "resolve_routine_failure", AsyncMock())
    await service._fire_loaded(trigger, activation_id=uuid.uuid4())
    message = execute.await_args.args[2]
    assert "Check command output (exit 0):\n2 new files" in message
    assert trigger.last_check_status == "passed"
    assert trigger.last_check_at is not None


@pytest.mark.parametrize(
    ("status", "reason", "attempt_status"),
    [
        ("skipped_by_check", "skipped_by_check", "skipped"),
        ("timeout", "check_timeout", "failed"),
        ("error", "check_error", "failed"),
    ],
)
async def test_fire_skips_when_check_does_not_pass(
    monkeypatch, status, reason, attempt_status
) -> None:
    from app.services.agent_runner import AgentRunnerService

    outcome = CheckOutcome(status=status, output_excerpt="nope")
    service = _fire_service(monkeypatch, outcome)
    claimed_at = datetime.now(UTC)
    trigger = _check_trigger(
        one_shot=False,
        conversation_mode="continue",
        next_fire_at=claimed_at,
        interval_seconds=300,
    )
    execute = AsyncMock()
    monkeypatch.setattr(AgentRunnerService, "execute", execute)
    health = MagicMock()
    health.check_failed = AsyncMock(return_value=False)
    monkeypatch.setattr(module, "RoutineHealthService", lambda _db: health)
    await service._fire_loaded(trigger, activation_id=uuid.uuid4(), claimed_at=claimed_at)
    execute.assert_not_awaited()
    assert trigger.last_check_status == status
    assert trigger.last_check_output_excerpt == "nope"
    # The un-advanced schedule moves past this occurrence.
    assert trigger.next_fire_at > claimed_at + timedelta(seconds=60)
    attempt = service._record_attempt.await_args
    assert attempt.kwargs["stage"] == "check"
    assert attempt.kwargs["reason"] == reason
    assert attempt.kwargs["status"] == attempt_status
    if status == "skipped_by_check":
        health.check_failed.assert_not_awaited()
    else:
        health.check_failed.assert_awaited_once()


async def test_fire_fresh_check_keys_its_workspace_on_the_activation(monkeypatch) -> None:
    """A fresh fire has no conversation yet, so the check workspace keys on
    the activation - the same fresh shape the run would get - and no run
    log is opened for a skipped occurrence."""
    outcome = CheckOutcome(status="skipped_by_check", output_excerpt="nothing new")
    service = _fire_service(monkeypatch, outcome)
    claimed_at = datetime.now(UTC)
    trigger = _check_trigger(
        one_shot=False,
        conversation_mode="fresh",
        next_fire_at=claimed_at,
        interval_seconds=300,
    )
    health = MagicMock()
    health.check_failed = AsyncMock(return_value=False)
    monkeypatch.setattr(module, "RoutineHealthService", lambda _db: health)
    activation_id = uuid.uuid4()
    await service._fire_loaded(trigger, activation_id=activation_id, claimed_at=claimed_at)
    assert service.checks.run.await_args.kwargs["conversation_id"] == activation_id
    service._run_log.assert_not_awaited()
    assert trigger.last_check_status == "skipped_by_check"


async def test_check_auto_stop_notifies_the_creator(monkeypatch) -> None:
    outcome = CheckOutcome(status="error", output_excerpt="host down")
    service = _fire_service(monkeypatch, outcome)
    trigger = _check_trigger(one_shot=False, conversation_mode="continue")
    trigger.consecutive_failures = 3
    trigger.auto_stopped_at = datetime.now(UTC)
    health = MagicMock()
    health.check_failed = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "RoutineHealthService", lambda _db: health)
    notice = AsyncMock()
    monkeypatch.setattr(module.NotificationService, "routine_blocked", notice)
    await service._fire_loaded(trigger, activation_id=uuid.uuid4())
    notice.assert_awaited_once()
    assert notice.await_args.kwargs["detail"] == "trigger_auto_stopped"
    assert notice.await_args.kwargs["reason"] == "check"
    assert notice.await_args.kwargs["failures"] == 3


async def test_update_refuses_check_on_event_one_shot_and_local(monkeypatch) -> None:
    service = _service()
    for trigger in (
        _trigger(trigger_type="event", event_source="webhook"),
        _trigger(one_shot=True),
        _trigger(local_target={"folder": "/home/user/work"}),
    ):
        service._owned = AsyncMock(return_value=trigger)
        with pytest.raises(BadRequestError):
            await service.update(
                _ctx(),
                trigger.agent_id,
                trigger.id,
                TriggerUpdate(check_command="true"),
            )


async def test_create_refuses_check_on_one_time_routine() -> None:
    service = _service()
    with pytest.raises(BadRequestError, match="only fire"):
        await service.create(
            _ctx(),
            uuid.uuid4(),
            TriggerCreate(
                prompt="summarise",
                schedule_kind="interval",
                interval_seconds=300,
                check_command="true",
            ),
            run_once_at=datetime.now(UTC) + timedelta(hours=1),
        )


async def test_update_refuses_local_target_while_check_set() -> None:
    service = _service()
    trigger = _trigger(check_command="true")
    service._owned = AsyncMock(return_value=trigger)
    with pytest.raises(BadRequestError, match="check command"):
        await service.update(
            _ctx(),
            trigger.agent_id,
            trigger.id,
            TriggerUpdate(local_target=LocalTarget(folder="/approved")),
        )


def test_audit_never_records_the_check_command() -> None:
    from app.services.agent_trigger import _audit_changes

    assert _audit_changes({"check_command": "curl -H 'Authorization: Bearer x'"}) == {
        "check_command": True
    }
    assert _audit_changes({"check_command": None}) == {"check_command": False}


async def test_check_failures_count_and_auto_stop(monkeypatch) -> None:
    from app.services import routine_health
    from app.services.routine_health import RoutineHealthService

    monkeypatch.setattr(routine_health.health_repo, "observe", AsyncMock(return_value=3))
    service = RoutineHealthService(MagicMock())
    service.db.flush = AsyncMock()
    trigger = _check_trigger(
        one_shot=False,
        max_failures=3,
        consecutive_failures=2,
        health_reset_at=None,
        ends_at=None,
        auto_stopped_at=None,
    )
    assert await service.check_failed(trigger, at=datetime.now(UTC)) is True
    assert trigger.is_active is False
    assert trigger.consecutive_failures == 3
    assert trigger.auto_stopped_at is not None

    # A disabled limit still counts; it just never stops the routine.
    trigger = _check_trigger(
        one_shot=False,
        max_failures=None,
        consecutive_failures=2,
        health_reset_at=None,
        ends_at=None,
        auto_stopped_at=None,
    )
    assert await service.check_failed(trigger, at=datetime.now(UTC)) is False
    assert trigger.is_active is True
    assert trigger.consecutive_failures == 3


def test_check_command_is_part_of_the_reviewed_intent() -> None:
    from app.services.routine_sources import routine_intent

    trigger = _trigger()
    before = routine_intent(trigger)
    trigger.check_command = "true"
    trigger.check_timeout_seconds = 30
    assert routine_intent(trigger) != before
