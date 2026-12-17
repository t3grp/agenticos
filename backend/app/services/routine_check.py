"""The deterministic check gate before a scheduled routine fire (#552).

A schedule may carry a shell command. Before the agent run is created the
command runs in the same sandbox workspace the run would work in - the
agent's own, or its project's - with an empty environment: no vault secret
is unsealed or injected for a check, so a gate can read workspace files and
call out, but it cannot spend a credential the agent's tools would use.

Exit 0 fires, and the bounded stdout joins the prompt so the agent sees
what the gate saw. A non-zero exit skips the occurrence - the routine is
working as designed, nothing is wrong. A timeout or any execution error
also skips, fail-closed: a gate that cannot answer must not wave the run
through, and the caller counts it toward the routine's auto-stop limit.

Only a service sandbox with shell enabled can run a check. A `state`
workspace is files with no shell, a `local` one is the creator's own
computer (reached through its device consent flow, not from a pre-run
gate), and an agent with no sandbox has nowhere to run anything. Those
are check errors, recorded as such, rather than a silent pass - the
smallest honest behaviour until a shell-less check exists.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.capabilities.sandbox._identity import WorkspaceIdentity
from app.core.permissions import AuthContext
from app.db.models.agent_trigger import (
    CHECK_OUTPUT_MAX_CHARS,
    DEFAULT_CHECK_TIMEOUT_SECONDS,
    MAX_CHECK_TIMEOUT_SECONDS,
    AgentTrigger,
    CheckStatus,
)
from app.repositories import project as project_repo
from app.services.agent_registry import AgentRegistryService
from app.services.sandbox_workspace import OpenWorkspace, SandboxWorkspaceService, sandbox_config

logger = logging.getLogger(__name__)

CheckOutcomeStatus = Literal["passed", "skipped_by_check", "timeout", "error"]


@dataclass(frozen=True)
class CheckOutcome:
    """One gate verdict. `stdout` is bounded and only set on a pass."""

    status: CheckOutcomeStatus
    output_excerpt: str | None
    stdout: str = ""

    @property
    def passed(self) -> bool:
        return self.status == CheckStatus.PASSED.value


def _excerpt(stdout: str, stderr: str) -> str | None:
    parts = [part.rstrip() for part in (stdout, stderr) if part.strip()]
    if not parts:
        return None
    return "\n".join(parts)[:CHECK_OUTPUT_MAX_CHARS]


def _error(message: str) -> CheckOutcome:
    return CheckOutcome(status=CheckStatus.ERROR.value, output_excerpt=message)


class RoutineCheckGate:
    """Runs one trigger's check command in its agent's sandbox workspace."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.agents = AgentRegistryService(db)
        self.workspaces = SandboxWorkspaceService(db)

    async def run(
        self,
        ctx: AuthContext,
        trigger: AgentTrigger,
        *,
        conversation_id: UUID,
        activation_id: UUID,
    ) -> CheckOutcome:
        command = trigger.check_command
        if not isinstance(command, str) or not command.strip():
            return _error("No check command is configured.")
        timeout = trigger.check_timeout_seconds or DEFAULT_CHECK_TIMEOUT_SECONDS
        timeout = max(1, min(int(timeout), MAX_CHECK_TIMEOUT_SECONDS))
        if trigger.local_target is not None:
            return _error("Check commands do not run on a routine that works on your computer.")
        opened: OpenWorkspace | CheckOutcome | None = None
        try:
            opened = await self._open(ctx, trigger, conversation_id, activation_id)
            if isinstance(opened, CheckOutcome):
                return opened
            assert opened is not None
            result = await asyncio.wait_for(
                opened.workspace.run(command, shell=True, timeout=timeout, env={}),  # noqa: S604 - the author's own check command, in their sandbox
                timeout=timeout + 10,
            )
        except TimeoutError:
            return CheckOutcome(
                status=CheckStatus.TIMEOUT.value,
                output_excerpt=f"Check command timed out after {timeout} seconds.",
            )
        except Exception:
            logger.exception("routine_check_failed", extra={"trigger_id": str(trigger.id)})
            return _error("Check command could not run in the agent's sandbox workspace.")
        finally:
            if opened is not None and not isinstance(opened, CheckOutcome):
                failure = await self.workspaces.close(opened)
                if failure is not None:
                    logger.warning(
                        "routine_check_workspace_close_failed",
                        extra={"trigger_id": str(trigger.id)},
                    )
        stdout = result.stdout or ""
        excerpt = _excerpt(stdout, result.stderr or "")
        if result.exit_code == 0:
            return CheckOutcome(
                status=CheckStatus.PASSED.value,
                output_excerpt=excerpt,
                stdout=stdout[:CHECK_OUTPUT_MAX_CHARS],
            )
        return CheckOutcome(
            status=CheckStatus.SKIPPED_BY_CHECK.value,
            output_excerpt=excerpt or f"Check command exited {result.exit_code}.",
        )

    async def _open(
        self,
        ctx: AuthContext,
        trigger: AgentTrigger,
        conversation_id: UUID,
        activation_id: UUID,
    ) -> OpenWorkspace | CheckOutcome:
        """The workspace the fire's run would use, or why a check cannot run there."""
        if trigger.project_id is not None:
            project = await project_repo.get(
                self.db, trigger.project_id, organization_id=ctx.organization_id
            )
            if project is None:
                return _error("The routine's project is unavailable.")
            if project.backend != "service":
                return _error(
                    "Check commands need a container-backed project workspace; "
                    "this project's workspace has no shell."
                )
            return await self.workspaces.open_project(ctx, project)
        if trigger.pinned_version_id is not None:
            _agent, spec, _version = await self.agents.get_pinned_spec(
                ctx, trigger.agent_id, trigger.pinned_version_id
            )
        else:
            _agent, spec, _version = await self.agents.get_runnable_spec(
                ctx, trigger.agent_id, environment_id=trigger.environment_id
            )
        config = sandbox_config(spec)
        if config is None:
            return _error(
                "Check commands need the Sandbox capability on the agent; "
                "this agent has no sandbox workspace."
            )
        if config.backend != "service" or not config.include_execute:
            return _error(
                "Check commands need a service sandbox with shell commands enabled; "
                "this agent's workspace has no shell."
            )
        identity = WorkspaceIdentity(
            organization_id=ctx.organization_id,
            agent_id=trigger.agent_id,
            # A run-scoped workspace keys on the run, which does not exist
            # yet; the activation is this occurrence's identity, so the
            # check gets the same fresh, empty workspace shape the run
            # would, and closing releases it.
            run_id=activation_id,
            conversation_id=conversation_id,
            user_id=(
                None
                if ctx.user_id is None
                or ctx.subject_is_publisher_fallback
                or ctx.api_key_id is not None
                else str(ctx.user_id)
            ),
            project_id=trigger.project_id,
        )
        opened = await self.workspaces.open(spec, ctx=ctx, identity=identity)
        if opened is None:
            return _error("The agent's sandbox workspace is unavailable.")
        return opened
