"""Parked tool-call approve/reject policy owned by the authorization engine.

Roles and grants alone cannot express these rules: a person-only platform call
that always asks may be approved only by that person in a personal session, while
operators with `approvals:decide` may still reject it, and a call through the
person's own MCP account may be answered by them as well as by those operators.
"""

from uuid import UUID

from app.core.audit import current_impersonator
from app.core.permissions import AuthContext, Perm, Scope
from app.services.approval_authority import decides_as_starter
from app.services.authz.principals import PrincipalService
from app.services.personal_policy import in_person_for


def own_run(
    *,
    user_id: UUID | None,
    person_id: UUID | None,
    credential_is_key: bool,
) -> bool:
    """Whether the subject is `person_id` without presenting an API key."""
    return user_id is not None and not credential_is_key and person_id == user_id


def runs_as_its_person(*, always_asks: bool, platform_call: bool) -> bool:
    """Whether this is a call of the platform's own tools that always asks.

    Such a call runs with the platform authority of the person its run acts for,
    so only that person's answer may release it. `platform_call` is the mark the
    platform binding put on the tool and the call recorded when it parked, never
    a reading of its name, which a binding may rename to anything.
    """
    return always_asks and platform_call


def answerable_by_person(
    *, always_asks: bool, platform_call: bool, person_may_answer: bool
) -> bool:
    """Whether the run's own person may answer this call without `approvals:decide`.

    Their own platform call that always asks, or a call through their own account on
    an MCP server (`ToolApproval.person_may_answer`). The first is theirs alone to
    approve; the second an approver may still approve as well.
    """
    return person_may_answer or runs_as_its_person(
        always_asks=always_asks, platform_call=platform_call
    )


def answers_as_person(
    *,
    user_id: UUID | None,
    person_id: UUID | None,
    credential_is_key: bool,
    subject_is_publisher_fallback: bool,
    impersonator_id: UUID | None,
) -> bool:
    """Whether the subject is `person_id`, signed in as themselves.

    Neither a key, the person's own included, nor an administrator impersonating
    them gives the fresh answer a call that always asks waits for.
    """
    return (
        own_run(user_id=user_id, person_id=person_id, credential_is_key=credential_is_key)
        and not subject_is_publisher_fallback
        and impersonator_id is None
    )


def may_decide_call(
    *,
    holds_approvals_decide: bool,
    always_asks: bool,
    platform_call: bool,
    person_may_answer: bool,
    answers_as_person: bool,
) -> bool:
    """Whether the principal may answer this parked call at all (approve or reject).

    `holds_approvals_decide` is the fork's decide authority for this call - a
    privileged decider (`approvals:decide` at `ALL`) or the run's own starter
    deciding at `OWN` - never a bare any-scope hold, which would let a member
    or builder answer somebody else's call.
    """
    return holds_approvals_decide or (
        answerable_by_person(
            always_asks=always_asks,
            platform_call=platform_call,
            person_may_answer=person_may_answer,
        )
        and answers_as_person
    )


def may_approve_call(
    *,
    holds_approvals_decide: bool,
    is_app_admin: bool,
    tool_id: str,
    always_asks: bool,
    platform_call: bool,
    person_may_answer: bool,
    answers_as_person: bool,
    content_hidden: bool,
    capability_tool_id: str | None = None,
) -> bool:
    """Whether an approval would be accepted, so a surface offers Approve.

    `holds_approvals_decide` carries the same privileged-or-starter meaning as
    in :func:`may_decide_call`. A platform call keeps the person-only rule
    including legacy `agenticos_*` names without the binding's mark, unless a
    capability's stable id says what the tool is; that classification only
    restricts an approval, it grants no authority.
    """
    if always_asks and content_hidden:
        return False
    if tool_id == "agenticos_change_deployment" and not is_app_admin:
        return False
    if always_asks and (
        platform_call or (capability_tool_id is None and tool_id.startswith("agenticos_"))
    ):
        return answers_as_person and (
            holds_approvals_decide
            or runs_as_its_person(always_asks=always_asks, platform_call=platform_call)
        )
    return holds_approvals_decide or (person_may_answer and answers_as_person)


def described_for_call(
    *,
    user_id: UUID | None,
    person_id: UUID | None,
    credential_is_key: bool,
    platform_call: bool,
) -> bool:
    """Whether the principal may read the stored description of a parked call."""
    return not platform_call or own_run(
        user_id=user_id, person_id=person_id, credential_is_key=credential_is_key
    )


def described_for(ctx: AuthContext, person_id: UUID | None, *, platform_call: bool) -> bool:
    """Whether `ctx` may read the stored description of a parked call.

    A platform call is described with the names its run's person may read - an
    agent, a skill, a dataset - so only that person reads them; everyone else
    decides from its arguments. Any other call's description has its own rule.
    """
    return described_for_call(
        user_id=ctx.user_id,
        person_id=person_id,
        credential_is_key=ctx.api_key_id is not None,
        platform_call=platform_call,
    )


def answers_for(
    ctx: AuthContext,
    person_id: UUID | None,
    *,
    impersonator_id: UUID | None = None,
) -> bool:
    """Whether `ctx` is `person_id`, signed in as themselves.

    When `impersonator_id` is omitted, the request-scoped impersonator is read so
    existing AuthContext call sites keep working. Migrated Principal paths pass it
    explicitly.
    """
    if impersonator_id is None:
        impersonator_id = current_impersonator()
    return answers_as_person(
        user_id=ctx.user_id,
        person_id=person_id,
        credential_is_key=ctx.api_key_id is not None,
        subject_is_publisher_fallback=ctx.subject_is_publisher_fallback,
        impersonator_id=impersonator_id,
    )


def _privileged_or_starter(
    ctx: AuthContext, person_id: UUID | None, impersonator_id: UUID | None
) -> bool:
    """`approvals:decide` at `ALL`, or the run's starter deciding their own run.

    Mirrors `app.services.approvals.may_decide`: a member or builder holds the
    permission at `OWN` for runs they started, so a bare hold is not authority
    over anybody else's call. An explicitly named impersonator closes the
    starter path, as the ambient one does inside `decides_as_starter`.
    """
    return ctx.scope_for(Perm.APPROVALS_DECIDE) is Scope.ALL or (
        impersonator_id is None and decides_as_starter(ctx, person_id)
    )


def may_decide(
    ctx: AuthContext,
    *,
    always_asks: bool,
    platform_call: bool,
    person_may_answer: bool,
    person_id: UUID | None,
    impersonator_id: UUID | None = None,
) -> bool:
    """Whether `ctx` may answer this parked call at all.

    `approvals:decide` at `ALL`, the run's own starter deciding at `OWN`, or
    the call's own person answering a call that is theirs to answer
    (`answerable_by_person`), which needs no permission beyond being that person.
    """
    return may_decide_call(
        holds_approvals_decide=_privileged_or_starter(ctx, person_id, impersonator_id),
        always_asks=always_asks,
        platform_call=platform_call,
        person_may_answer=person_may_answer,
        answers_as_person=answers_for(ctx, person_id, impersonator_id=impersonator_id),
    )


def may_approve(
    ctx: AuthContext,
    *,
    tool_id: str,
    always_asks: bool,
    platform_call: bool,
    person_may_answer: bool,
    person_id: UUID | None,
    content_hidden: bool,
    capability_tool_id: str | None = None,
    impersonator_id: UUID | None = None,
) -> bool:
    """Whether an approval from `ctx` would be accepted, so a surface offers Approve."""
    return may_approve_call(
        holds_approvals_decide=_privileged_or_starter(ctx, person_id, impersonator_id),
        is_app_admin=PrincipalService.app_admin_bypass_for(ctx),
        tool_id=tool_id,
        always_asks=always_asks,
        platform_call=platform_call,
        person_may_answer=person_may_answer,
        answers_as_person=answers_for(ctx, person_id, impersonator_id=impersonator_id),
        content_hidden=content_hidden,
        capability_tool_id=capability_tool_id,
    )


def personal_session(ctx: AuthContext, *, impersonator_id: UUID | None = None) -> bool:
    """Whether `ctx` is a console session the named person themselves may answer in.

    Workflow approvals use this for direct assignee paths. When `impersonator_id`
    is omitted, the request-scoped impersonator is read.
    """
    if impersonator_id is None:
        impersonator_id = current_impersonator()
    return (
        in_person_for(ctx)
        and ctx.api_key_id is None
        and ctx.key_scopes is None
        and ctx.source_conversation_id is None
        and impersonator_id is None
    )


def may_read_workflow_approvals(ctx: AuthContext, *, impersonator_id: UUID | None = None) -> bool:
    """Whether the caller may open the workflow approval queue at all.

    A privileged decider (`approvals:decide` at `ALL`) reads the organization's
    queue; anybody else only in a personal session, where the queue narrows to
    the requests that name them. A bare any-scope hold - a member's `OWN`, or a
    key scoped to decide - is not a way into the queue.
    """
    return ctx.scope_for(Perm.APPROVALS_DECIDE) is Scope.ALL or personal_session(
        ctx, impersonator_id=impersonator_id
    )


def may_decide_workflow_step(
    *,
    holds_approvals_decide: bool,
    personal_session: bool,
    subject_id: UUID,
    named_user_ids: set[str],
    named_via_groups: set[str] | None,
) -> bool:
    """Whether the caller may decide one workflow approval step.

    A workflow step is somebody else's work by design, so only a privileged
    decider may decide one: `holds_approvals_decide` must be the `ALL`-scope
    hold, never a member's `OWN`. Being named, even in a personal session,
    lets a non-decider read the request - it does not let them decide it, so
    `personal_session` is retained for the call-site shape and grants nothing.
    A privileged decider must still be named (or the step names nobody).
    """
    del personal_session
    if not holds_approvals_decide:
        return False
    # None means unrestricted by group. An empty set is a configured group
    # without any eligible members, including a group that was deleted.
    if not named_user_ids and named_via_groups is None:
        return True
    return str(subject_id) in named_user_ids or (
        named_via_groups is not None and str(subject_id) in named_via_groups
    )


def may_resume_parked(*, holds_approvals_decide: bool, past_own_call: bool) -> bool:
    """Whether the caller may continue a parked run past its decided calls.

    `holds_approvals_decide` is the privileged-or-starter authority for this
    run, as in :func:`may_decide_call` - resuming spends as the resumer, so a
    bare any-scope hold must not continue somebody else's run.
    """
    return holds_approvals_decide or past_own_call


def can_remember_run(
    *,
    user_id: UUID | None,
    run_user_id: UUID | None,
    run_surface: str | None,
    credential_is_key: bool,
    subject_is_publisher_fallback: bool,
    impersonator_id: UUID | None,
    parent_run_id: UUID | None,
    conversation_id: UUID | None,
    agent_version_id: UUID | None,
    test_spec: object | None,
) -> bool:
    """Whether this run is one whose tool approvals the person may remember in chat."""
    return (
        run_surface == "web"
        and user_id is not None
        and run_user_id == user_id
        and not credential_is_key
        and not subject_is_publisher_fallback
        and impersonator_id is None
        and parent_run_id is None
        and conversation_id is not None
        and agent_version_id is not None
        and test_spec is None
    )


def can_remember_in_run(
    ctx: AuthContext,
    *,
    run_user_id: UUID | None,
    run_surface: str | None,
    parent_run_id: UUID | None,
    conversation_id: UUID | None,
    agent_version_id: UUID | None,
    test_spec: object | None,
    impersonator_id: UUID | None = None,
) -> bool:
    """AuthContext adapter for `can_remember_run`."""
    if impersonator_id is None:
        impersonator_id = current_impersonator()
    return can_remember_run(
        user_id=ctx.user_id,
        run_user_id=run_user_id,
        run_surface=run_surface,
        credential_is_key=ctx.api_key_id is not None,
        subject_is_publisher_fallback=ctx.subject_is_publisher_fallback,
        impersonator_id=impersonator_id,
        parent_run_id=parent_run_id,
        conversation_id=conversation_id,
        agent_version_id=agent_version_id,
        test_spec=test_spec,
    )
