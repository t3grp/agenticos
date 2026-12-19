"""Tests for per-agent pause (#219).

The shape being defended: pausing is an operator's stop that lands
everywhere an agent can act - new runs refuse at resolve time, a trigger
fire is skipped without disabling the trigger, and a run already in flight
stops at its next tool call because the guard re-reads the pause before
every call rather than trusting the spec it resolved at the start.
Resuming restores all three, and only somebody who may edit the agent -
the permission archiving takes - may pause or resume it.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agents.capabilities._agent_pause import AgentPauseGuard
from app.agents.deps import AgentDeps
from app.core.exceptions import AgentPausedError, BadRequestError, NotFoundError
from app.core.permissions import AuthContext, OrgRoleName, Perm
from app.db.models.agent import AgentStatus
from app.services.agent_registry import AgentRegistryService
from app.services.agent_trigger import AgentTriggerService
from app.services.authz import PrincipalService

REGISTRY_PATH = "app.services.agent_registry"


def _ctx() -> AuthContext:
    return AuthContext(user_id=uuid.uuid4(), organization_id=uuid.uuid4(), role=OrgRoleName.OWNER)


def _agent(ctx: AuthContext, **overrides):
    agent = MagicMock()
    agent.id = uuid.uuid4()
    agent.organization_id = ctx.organization_id
    agent.owner_user_id = ctx.user_id
    agent.name = "Support"
    agent.status = AgentStatus.PUBLISHED.value
    agent.paused_at = None
    agent.paused_by_user_id = None
    agent.pause_reason = None
    agent.current_version_id = uuid.uuid4()
    # A plain agent, not one a workflow step configures (upstream 1.121+):
    # a MagicMock workflow_id would route `get` through the workflow gate.
    agent.workflow_id = None
    agent.shipped_template = None
    for key, value in overrides.items():
        setattr(agent, key, value)
    return agent


def _paused_agent(ctx: AuthContext):
    return _agent(
        ctx,
        paused_at=datetime.now(UTC),
        paused_by_user_id=ctx.user_id,
        pause_reason="Answering wrongly",
    )


class TestPauseAndResume:
    @pytest.mark.anyio
    async def test_pausing_records_who_when_and_why_and_audits_it(self):
        ctx = _ctx()
        agent = _agent(ctx)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            patch(
                f"{REGISTRY_PATH}.agent_repo.update", new=AsyncMock(return_value=agent)
            ) as update,
            patch(f"{REGISTRY_PATH}.record_audit", new=AsyncMock()) as audit,
        ):
            await AgentRegistryService(MagicMock()).pause(ctx, agent.id, reason="Runaway")

        written = update.call_args.kwargs["update_data"]
        assert written["paused_at"] is not None
        assert written["paused_by_user_id"] == ctx.subject_id
        assert written["pause_reason"] == "Runaway"
        assert audit.call_args.kwargs["action"] == "agent.paused"
        assert audit.call_args.kwargs["details"] == {"reason": "Runaway"}

    @pytest.mark.anyio
    async def test_pausing_twice_keeps_the_first_pause(self):
        ctx = _ctx()
        agent = _paused_agent(ctx)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            patch(f"{REGISTRY_PATH}.agent_repo.update", new=AsyncMock()) as update,
            patch(f"{REGISTRY_PATH}.record_audit", new=AsyncMock()) as audit,
        ):
            result = await AgentRegistryService(MagicMock()).pause(ctx, agent.id, reason="Again")

        assert result is agent
        update.assert_not_awaited()
        audit.assert_not_awaited()

    @pytest.mark.anyio
    async def test_an_archived_agent_cannot_be_paused(self):
        ctx = _ctx()
        agent = _agent(ctx, status=AgentStatus.ARCHIVED.value)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            pytest.raises(BadRequestError, match="archived"),
        ):
            await AgentRegistryService(MagicMock()).pause(ctx, agent.id)

    @pytest.mark.anyio
    async def test_resuming_clears_the_pause_and_audits_it(self):
        ctx = _ctx()
        agent = _paused_agent(ctx)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            patch(
                f"{REGISTRY_PATH}.agent_repo.update", new=AsyncMock(return_value=agent)
            ) as update,
            patch(f"{REGISTRY_PATH}.record_audit", new=AsyncMock()) as audit,
        ):
            await AgentRegistryService(MagicMock()).resume(ctx, agent.id)

        assert update.call_args.kwargs["update_data"] == {
            "paused_at": None,
            "paused_by_user_id": None,
            "pause_reason": None,
        }
        assert audit.call_args.kwargs["action"] == "agent.resumed"

    @pytest.mark.anyio
    async def test_resuming_an_agent_that_is_not_paused_is_refused(self):
        ctx = _ctx()
        agent = _agent(ctx)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            pytest.raises(BadRequestError, match="not paused"),
        ):
            await AgentRegistryService(MagicMock()).resume(ctx, agent.id)

    @pytest.mark.anyio
    @pytest.mark.parametrize("action", ["pause", "resume"])
    @pytest.mark.security
    async def test_pausing_takes_the_edit_permission(self, action):
        """Whoever may not edit the agent may not stop it either: the refusal
        is the grant-aware `get`'s, reported as not found."""
        ctx = _ctx()
        agent_id = uuid.uuid4()
        service = AgentRegistryService(MagicMock())

        with (
            patch.object(
                AgentRegistryService,
                "get",
                new=AsyncMock(side_effect=NotFoundError(message="Agent not found")),
            ) as get,
            pytest.raises(NotFoundError),
        ):
            await getattr(service, action)(ctx, agent_id)

        assert get.call_args.kwargs["perm"] == Perm.AGENTS_EDIT


class TestNewRunsRefuse:
    @pytest.mark.anyio
    async def test_a_paused_agent_refuses_new_runs_with_the_reason(self):
        ctx = _ctx()
        agent = _paused_agent(ctx)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            patch(
                f"{REGISTRY_PATH}.organization_assistant_repo.for_agent",
                new=AsyncMock(return_value=None),
            ),
            pytest.raises(AgentPausedError, match="is paused: Answering wrongly"),
        ):
            await AgentRegistryService(MagicMock()).get_runnable_spec(ctx, agent.id)

    @pytest.mark.anyio
    async def test_a_paused_agent_refuses_a_pinned_version_too(self):
        """Delegation and workflow steps pin a version; a pause stops those
        runs as well, not only the ones that follow the live version."""
        ctx = _ctx()
        agent = _paused_agent(ctx)

        with (
            patch(f"{REGISTRY_PATH}.agent_repo.get", new=AsyncMock(return_value=agent)),
            pytest.raises(AgentPausedError, match="is paused"),
        ):
            await AgentRegistryService(MagicMock()).get_pinned_spec(ctx, agent.id, uuid.uuid4())


class TestTriggerFire:
    @pytest.mark.anyio
    async def test_a_paused_agents_trigger_is_skipped_not_disabled(self):
        """The fire records why it did not run and the trigger stays active,
        so resuming the agent restores its routines with it."""
        ctx = _ctx()
        agent = _paused_agent(ctx)
        trigger = MagicMock()
        trigger.is_active = True
        trigger.ends_at = None
        trigger.source_id = None
        trigger.agent_id = agent.id
        trigger.name = "Morning report"

        service = AgentTriggerService.__new__(AgentTriggerService)
        service.db = MagicMock()
        service.agents = MagicMock()
        service.agents.get = AsyncMock(return_value=agent)
        service.sources = MagicMock()
        service.sources.require_current = AsyncMock()
        service._stop_for_monthly_budget = AsyncMock(return_value=False)
        service._record_attempt = AsyncMock()
        service._disable = AsyncMock()

        with patch.object(PrincipalService, "for_trigger_fire", new=AsyncMock(return_value=ctx)):
            await service._fire_loaded(trigger, activation_id=uuid.uuid4())

        service._record_attempt.assert_awaited_once()
        assert service._record_attempt.call_args.kwargs["reason"] == "agent_paused"
        service._disable.assert_not_awaited()


class TestRunInProgress:
    """The guard reads the pause fresh before each tool call, so a pause set
    mid-run blocks the next call and a resume lets the one after it run."""

    def _call(self, guard, deps, handler):
        ctx = SimpleNamespace(deps=deps)
        call = SimpleNamespace(tool_name="send_email")
        return guard.wrap_tool_execute(
            ctx, call=call, tool_def=MagicMock(), args={}, handler=handler
        )

    @pytest.mark.anyio
    async def test_pausing_mid_run_blocks_the_next_tool_call(self):
        paused = {"reason": None}

        async def check(_organization_id, _agent_id):
            return paused["reason"]

        guard = AgentPauseGuard(check=check)
        deps = AgentDeps(organization_id=uuid.uuid4(), agent_id=uuid.uuid4())
        handler = AsyncMock(return_value="sent")

        assert await self._call(guard, deps, handler) == "sent"

        paused["reason"] = "Agent 'Support' is paused: Answering wrongly"
        refused = await self._call(guard, deps, handler)
        assert "refused" in refused
        assert "is paused: Answering wrongly" in refused
        assert handler.await_count == 1

        paused["reason"] = None
        assert await self._call(guard, deps, handler) == "sent"
        assert handler.await_count == 2

    @pytest.mark.anyio
    async def test_a_check_that_cannot_answer_refuses_the_call(self):
        async def check(_organization_id, _agent_id):
            raise RuntimeError("database unreachable")

        guard = AgentPauseGuard(check=check)
        deps = AgentDeps(organization_id=uuid.uuid4(), agent_id=uuid.uuid4())
        handler = AsyncMock(return_value="sent")

        refused = await self._call(guard, deps, handler)

        assert "refused" in refused
        handler.assert_not_awaited()

    @pytest.mark.anyio
    async def test_a_run_with_no_agent_row_is_not_checked(self):
        check = AsyncMock(side_effect=AssertionError("must not be called"))
        guard = AgentPauseGuard(check=check)
        handler = AsyncMock(return_value="sent")

        assert await self._call(guard, AgentDeps(), handler) == "sent"
        check.assert_not_awaited()


class TestPausedReasonRead:
    """The guard's fresh read: the reason in the operator's words, or nothing."""

    def _session(self, monkeypatch, row) -> None:
        result = MagicMock()
        result.one_or_none.return_value = row
        db = MagicMock()
        db.execute = AsyncMock(return_value=result)
        opened = MagicMock()
        opened.__aenter__ = AsyncMock(return_value=db)
        opened.__aexit__ = AsyncMock(return_value=None)
        monkeypatch.setattr("app.db.session.worker_session_maker", lambda: opened)

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            (
                SimpleNamespace(
                    name="Support",
                    paused_at=datetime.now(UTC),
                    pause_reason="Answering wrongly",
                ),
                "Agent 'Support' is paused: Answering wrongly",
            ),
            (
                SimpleNamespace(name="Support", paused_at=datetime.now(UTC), pause_reason=None),
                "Agent 'Support' is paused",
            ),
            (SimpleNamespace(name="Support", paused_at=None, pause_reason=None), None),
            (None, None),
        ],
    )
    async def test_the_reason_is_read_fresh_or_not_at_all(self, monkeypatch, row, expected):
        from app.agents.capabilities._agent_pause import paused_reason

        self._session(monkeypatch, row)

        assert await paused_reason(uuid.uuid4(), uuid.uuid4()) == expected


class TestTriggerPausedDuringTheRun:
    @pytest.mark.anyio
    @pytest.mark.parametrize("trigger_survives", [True, False])
    async def test_a_pause_landing_after_the_precheck_skips_without_disabling(
        self, trigger_survives
    ):
        """Paused between the pre-check and `execute`: the fire is recorded as
        skipped and the trigger stays active, exactly as the pre-check verdict."""
        ctx = _ctx()
        agent = _agent(ctx)
        trigger = MagicMock()
        trigger.id = uuid.uuid4()
        trigger.is_active = True
        trigger.ends_at = None
        trigger.source_id = None
        trigger.local_target = None
        trigger.agent_id = agent.id
        trigger.name = "Morning report"
        trigger.prompt = "Report"
        trigger.conversation_mode = "shared"
        trigger.chat_mode = "shared"
        trigger.result_mode = "chat"
        trigger.last_run_id = None
        trigger.one_shot = False
        trigger.environment_id = None
        trigger.pinned_version_id = None
        trigger.event_prompt_template = False

        service = AgentTriggerService.__new__(AgentTriggerService)
        service.db = MagicMock()
        service.db.rollback = AsyncMock()
        service.agents = MagicMock()
        service.agents.get = AsyncMock(return_value=agent)
        service.sources = MagicMock()
        service.sources.require_current = AsyncMock()
        service._stop_for_monthly_budget = AsyncMock(return_value=False)
        service._record_attempt = AsyncMock()
        service._disable = AsyncMock()
        service._run_log = AsyncMock(return_value=uuid.uuid4())

        runner = MagicMock()
        runner.execute = AsyncMock(
            side_effect=AgentPausedError(message="Agent 'Support' is paused")
        )
        activation_id = uuid.uuid4()
        with (
            patch.object(PrincipalService, "for_trigger_fire", new=AsyncMock(return_value=ctx)),
            patch(
                "app.services.agent_trigger.follow_signed_in_session",
                new=AsyncMock(),
            ),
            patch(
                "app.services.agent_trigger.device_wait_repo.get",
                new=AsyncMock(return_value=None),
            ),
            patch(
                "app.services.agent_trigger.agent_trigger_repo.get_by_id",
                new=AsyncMock(return_value=trigger if trigger_survives else None),
            ),
            patch(
                "app.services.agent_runner.AgentRunnerService",
                return_value=runner,
            ),
        ):
            await service._fire_loaded(trigger, activation_id=activation_id)

        service.db.rollback.assert_awaited_once()
        if trigger_survives:
            service._record_attempt.assert_awaited_once_with(
                trigger, activation_id, stage="preparation", reason="agent_paused"
            )
        else:
            # Deleted while the run was preparing: nothing left to record on.
            service._record_attempt.assert_not_awaited()
        service._disable.assert_not_awaited()
