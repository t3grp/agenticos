# Room lead routing and task handoffs

**Status: implemented and merged; deployed acceptance still pending.**
Room lead routing, bounded proposals, canonical task links and the review
handoff merged in `658a0398` and first deployed to staging in `v1.76.1-t3.3`
(19 November 2026) with lead policies off by default. That deploy record is
not acceptance: no signed-in synthetic multi-user run has been recorded, so
issue #115 stays open until the procedure under "Deployed acceptance" below
is executed on a deployed build and its evidence is posted there. The design
constraints below remain the reference for that review; tests and visual
fixtures do not establish deployed runtime acceptance.

Baseline: T3OS `080c12941ed06cce2e92b6b03910e94ace36469e`, inspected on
14 November 2026. Product benchmark:
[OpenBot v0.71.0](https://github.com/nightly-labs/openbot/releases/tag/v0.71.0).
The feature gap is room-level lead routing and visible handoffs, not the absence
of durable tasks or human review.

This continues [Agent and team tasks](agent-tasks.md), an older proposal. The
current code already implements much of that proposal. Preserve the older text
as history and use the verified baseline below for implementation.

## Existing systems and the remaining gap

| Verified existing source | Current behavior to preserve |
|---|---|
| `backend/app/services/room_submission.py`, `db/models/room_submission.py`, `schemas/room_submission.py` | Durable human posts, explicitly selected agent/version, ordered requests, idempotent submission and requester authority checks. |
| `backend/app/services/chat_room.py` and `worker/tasks/room_tasks.py` | Room events and queued execution. A socket is not the source of truth. |
| `backend/app/services/tasks.py` and `schemas/task.py` | Canonical task boards in Virtual Tables, human and agent assignees, optimistic revisions and explicit next actor. |
| `backend/app/services/task_execution.py` | Deferred execution, review handoff and refusal of an executing agent closing its own task. Completed runs become `waiting_for_user`; failures become `blocked`. |
| `backend/app/services/project_tracking.py` | Reviewed project tracking linked to an existing shared task board and routine. |
| `backend/app/services/conversation_tasks.py` | Private background topic delegation and return, with its own source-conversation authority restrictions. Do not remove those restrictions for room routing. |
| `frontend/src/components/chat/team-room-responder.tsx`, `team-room-queue.tsx` | Explicit responder choice and visible pending requests. |
| `frontend/src/components/tasks/tasks-panel.tsx` | Existing task display and edit surface to reuse. |

Add an optional named lead agent to a project room. A person can explicitly ask
the lead to answer or propose a handoff. Accepted handoffs create or reference
existing project tasks, with visible ownership and status in the room.

A normal human message stays a human message. Choosing a lead does not invoke
an agent on every post, authorize all specialists or cause agents to respond
to each other's summaries indefinitely.

## Dependency on subthreads work

The subthreads dependency has merged. Room cards reference its stable thread
identifier (`thread_root_message_id`); this feature does not create another
thread table, fork route, reply protocol or attachment implementation.
Foreign thread ids are refused without disclosing their existence.

## User flow

1. A member with project edit authority chooses a published lead agent and an
   allowed specialist list for the room. The server verifies those resources.
2. A participant chooses **Ask lead** on a message. The resulting submission
   names the requester and pinned lead version, as current room requests do.
3. The lead answers directly or proposes one or more task cards: title, expected
   result, specialist, accountable person, due time and review recipient.
4. The requester reviews the proposal. The first release requires human
   acceptance before creating tasks or starting specialists.
5. Each accepted item links to one task on the existing project board. The room
   shows its current canonical status and next actor.
6. The existing task execution path runs accepted work. Completion becomes
   **Waiting for review**, not **Done**.
7. The authorized reviewer accepts, requests changes or cancels through the
   existing task/outcome flow. The room card reflects the resulting state.

The lead cannot assign a person who lacks the required board access or spend a
specialist the requester cannot run. Being configured as a possible room lead
does not give every room participant that lead's private privileges.

## Proposed policy and proposal data

A room routing policy contains `organization_id`, `conversation_id`,
`lead_agent_id`, `lead_version_id`, permitted specialist ids/versions,
`enabled`, `max_items` and `revision`. The default is disabled.
Start with at most three proposed handoffs per explicit request.

A routing proposal records source room/subthread, source submission and message,
requester, frozen policy revision, lead run, item descriptions, proposal hash and
decision. It contains no credentials or private conversation transcript.
A proposal's text is untrusted model output until validated and reviewed.

Proposed item example:

```json
{
  "proposal_item_id": "<stable proposal item>",
  "title": "Reconcile the reviewed invoice batch",
  "expected_result": "A reconciliation file with the mismatches identified",
  "agent_id": "<authorized published specialist>",
  "agent_version_id": "<pinned version>",
  "accountable_user_id": "<eligible project member>",
  "due_at": "2026-11-16T09:00:00+08:00",
  "existing_task_id": null
}
```

A new `room_task_links` record stores only linkage and dispatch provenance:
organization, room/thread, source submission, proposal item, canonical task id,
accepted revision, requester and idempotency key. Task title, assignees, due time
and status stay in the existing task row, not a second mutable task store.

The expected result belongs in the task description initially. If a later typed
result/evidence field is added, extend the canonical task schema once and update
all task surfaces; do not hide a competing value in room metadata.

## APIs and dispatch contract

| Proposed route | Contract |
|---|---|
| `GET/PUT /v1/conversations/{id}/lead-policy` | Read eligible policy metadata or update it with expected revision. Resolve current project/room authority in the service. |
| Existing room-message creation | Support an explicit 'ask lead' intent resolved server-side to the policy's pinned agent/version. An omitted agent/intent still creates a human-only post. |
| `GET /v1/conversations/{id}/routing-proposals/{proposal_id}` | Authorized room members see a sanitized proposal; hidden resources are not enumerated. |
| `POST /v1/conversations/{id}/routing-proposals/{proposal_id}/accept` | Accept selected items with expected proposal revision and an idempotency key. Revalidate requester, policy and each resource. |
| `POST /v1/conversations/{id}/routing-proposals/{proposal_id}/discard` | Final decision with no task creation or dispatch. |
| `GET /v1/conversations/{id}/task-links` | Return room-safe cards derived from authorized canonical task rows. |

Acceptance runs in the request transaction. It uses `TaskService.create` with a
stable external id derived from the room proposal item, or verifies an explicitly
selected existing task. The task revision and link are committed before the
existing durable worker is allowed to execute. Use the existing background queue,
not socket events, to schedule work.

For existing tasks, the requester must already have edit authority and supply
the expected revision. Acceptance never silently overwrites another person's
assignment, changes a task's project or duplicates a task owned by an external
tracker. An external tracker link remains a link; its original tracker retains
authority unless the operator explicitly chooses local ownership.

The first release dispatches through the existing task lifecycle. It does not
force shared-room input through the private `ConversationTaskService.start`
path, whose owner-only source constraint is intentional. Future room-native
background topics need a separately reviewed adapter that preserves requester
identity and room audience; removing the private check is not that adapter.

## Status and review behavior

Use the canonical statuses unchanged:

| Canonical task state | Room card behavior |
|---|---|
| `planned` | Assigned and waiting for the scheduled start or next actor. |
| `in_progress` | Show linked execution and authorized next actor. |
| `waiting_for_user` | Show review needed and the authorized reviewer. Do not imply completed business work. |
| `blocked` | Show a bounded blocker and the next permitted action. |
| `done` | Reflect the accepted canonical task state and accessible evidence link. |
| `cancelled` | Show cancellation; never retry merely because the room reconnects. |

The lead may summarize visible state. It cannot set `done` because an execution
returned a successful status, accept its own result, create recursive handoff
trees or start new work from a delivered result. A manual reassignment increments
the task revision and makes stale proposed updates conflict.

Room cards do not reveal private working chats or Inbox cases. The current
`TaskService.get` intentionally limits those links. A result becomes visible in
the room only through a deliberate authorized summary/evidence attachment that
the room audience may access. Do not copy a private result body to make a card
look complete.

## Security and concurrency

Resolve room/project membership, task-board access and runnable agent versions
again at acceptance and execution. Use the original requester's current
authority, not the lead's author, project owner or worker's service account.
Revocation before execution blocks admission. Revocation during execution follows
existing cancellation and result-export checks.

Per-resource endpoints call services using `resolve_access`; a role-name check
must not erase a valid grant. Every id is organization-scoped and foreign-room
or foreign-thread ids are refused without disclosing their existence.

The source client message id, proposal item id and stable task external id form
the deduplication chain. Concurrent acceptance can produce one task and one
dispatch per item. An uncertain response is reconciled by that identity before
retry. Concurrent policy, assignment or task edits return `409` rather than
choosing whichever write finishes last.

No email, external chat message or third-party tracker write is sent just because
the lead assigned a task. External actions keep their ordinary explicit authority
and approval flow.

## Implementation and acceptance

### Frontend controls in the implementation candidate

Open **Lead & tasks** in a project room or its reply thread. A member with edit
authority can choose **Configure lead**, select a published cloud agent they may
run, allow up to twelve specialists and limit each proposal to one, two or three
items. Saving records the expected policy revision. A conflicting policy must be
reloaded and reviewed before another save.

The composer still defaults to a human-only post. Choose **Ask lead** explicitly
to ask the configured lead for help. The submission carries the policy revision;
the server chooses the pinned agent version. An earlier published version is a
version notice, not a permission verdict. Unknown submission outcomes retain the
original message ID, intent, policy revision and thread until acknowledged.
A first admission refusal with code `ROOM_LEAD_POLICY_CHANGED` writes no room
message or request: the composer keeps the text, reloads the policy and asks the
person to review the current lead before sending again. A generic conflict or a
later refusal while an earlier outcome is uncertain keeps the original frozen
token and payload. The backend checks exact-token replay before current policy
admission.

Proposal text is displayed as untrusted plain text. Review the expected result,
named accountable teammate when authorized, specialist and due time, then select
the items to **Accept selected**, or **Discard proposal**. Opening the panel,
selecting an item, receiving an event and polling never accept work. An uncertain
decision offers **Check and retry**: read the current decision first and only
replay the same decision token if it is still pending and permitted. Already
committed decisions are displayed without another POST.
Denied reconciliation reads and permission changes keep that uncertain token
across panel remounts; they cannot prove the earlier write failed. A definite
first decision POST refusal may clear its new attempt. A refused retry with
`400`, `403`, `404` or `422` keeps the earlier token because validation and
access checks can run before idempotency replay. A confirmed decided response or
the backend's post-lock `409` settles an existing attempt. Fresh permission and
redaction metadata takes precedence even when the proposal revision is unchanged.

Linked cards read status and next actor from canonical task metadata. A completed
agent run is **Waiting for review** until the existing task flow records the
reviewed outcome. Another teammate starts their own planned task through Tasks.
**Open task board** goes to the existing table route; the room does not invent an
exact task deep link or expose private working-chat or Inbox links. Room-wide
cards link to the existing reply thread; a thread view only shows that thread's
cards.
After explicit acceptance, canonical Task authority and the existing dispatcher
control execution. Deleting the source room removes its live proposal but keeps
an allowlisted review-provenance snapshot. It does not cancel the accepted task
or widen its authority. Room cards never expose private working-chat or Inbox
identifiers.

Reads are scoped by signed-in account, effective organization, room and thread.
Fresh reads recheck permission on opening, room events and a fifteen-second
recovery interval. Refused reads hide stale cards and controls. Account, tenant
or room changes reset local selections; late decisions cannot update a different
audience. Pages are bounded to fifty items and load more only on request.

`room-routing.integration.test.tsx`, the composer integration tests and the room
draft-hook tests cover explicit intent, immutable retries, acceptance authority,
canonical review status and audience boundaries. The separate
`room-routing-screenshots.spec.ts` renders clearly named synthetic policy,
proposal and task metadata on the actual room page at desktop and mobile widths.
Those images are fixture-only evidence; they do not prove provider execution
or live multi-user authorization. Task creation, dispatch deduplication and
authorization boundaries are covered by the integrated tests mapped below;
the deployed acceptance procedure after the table remains required to close
issue #115.

| Slice | Result | Required evidence |
|---|---|---|
| 1. Lead policy | Optional pinned lead and explicit Ask lead intent | Human-only posts remain inert; inaccessible or unpublished agents are refused; policy edits conflict correctly. |
| 2. Routing proposal | Validated proposal cards with human accept/discard | Model text cannot create tasks; item count bounded; recipient/agent authority verified; unrelated private metadata withheld. |
| 3. Task linkage | Canonical task creation/reference and one durable dispatch | Repeated/concurrent acceptance creates one task; queue restart cannot duplicate work; stale task revision is refused. |
| 4. Room status | Cards reflect canonical lifecycle and reviewed outcome | Agent cannot close its task; private working chats/results stay private; reviewer decision appears without polling-induced writes. |
| 5. Subthread integration | Cards and return summaries use accepted thread identity | Membership changes, account switches and foreign thread ids cannot cross audiences; no duplicate thread/fork/attachment code. |

Use synthetic projects, two authorized members, one outsider and two
organizations. Exercise human-only discussion, Ask lead, acceptance, task
execution, waiting-for-review, authorized completion, cancellation and
revocation. Include lost-response replay and two concurrent acceptors.

Do not provision a new task table for every agent or silently install a project
tracking routine. Existing task boards and reviewed tracking remain the only
sources of those resources.

### Acceptance evidence map

| #115 criterion | Proof in the repository (tests are added, not a CI result) |
|---|---|
| Pinned lead, explicit Ask lead, human posts inert | `test_room_submissions.py::test_posts_and_queue_are_atomic_idempotent_and_tenant_scoped` (human post has no request or job); `test_room_request_worker.py::test_only_explicit_ask_lead_injects_the_run_only_planning_capability`; `test_room_routing.py` policy compare-and-swap and pinned-request tests. |
| Bounded proposals, human accept/discard | `test_room_lead.py` (proposal tool only, bounded/unforgeable items); integration `test_discard_is_final_idempotent_and_never_starts_work`; room-specific item limit in `test_room_routing.py`. |
| One canonical task, one durable dispatch | Integration `test_explicit_acceptance_dispatches_once_and_cards_never_expose_working_chat_ids` (sequential replay), `test_concurrent_acceptance_replays_one_task_and_one_dispatch` (two sessions racing one decision), existing-task link and raced-pin rollback tests. |
| Stale policy/task/proposal revisions conflict | Integration `test_changed_task_revision_refuses_acceptance_and_keeps_the_proposal_pending`, `test_acceptance_rechecks_live_authority_and_review_context`, `test_ask_lead_retries_keep_the_original_intent_after_a_policy_change`. |
| Unauthorized, foreign, revoked fail without metadata leak | Integration `test_outsider_second_organization_and_revoked_requester_cannot_decide`, `test_database_constraints_refuse_cross_organization_handoff_links`, `test_specialist_pins_resolve_only_runnable_agents_in_the_callers_organization`, foreign-thread refusal in the subthread-cards test; only the original requester may decide. |
| Review handoff, not self-acceptance | `test_task_execution_boundaries.py` and `tests/integration/test_tasks.py` (completed runs become `waiting_for_user`; the executing agent cannot close its task); integration `test_room_card_follows_canonical_review_and_cancellation`. |
| Private chats/results stay private | Card serialization assertions in the explicit-acceptance integration test (no working-chat or outcome ids); source-room deletion provenance test. |
| Lost acknowledgement | Same-decision replay in the explicit-acceptance and concurrent-acceptance integration tests; Ask lead retry keeps the original intent after a policy change. |

### Deployed acceptance (not yet run)

Run this on staging with disposable synthetic accounts only: two authorized
members of one organization, an outsider, and a second organization, using
only published agents the requester may run. Record the deployed version and
each step's result on issue #115; a health check alone is not acceptance.

1. Confirm the deployed version and that `/api/v1/health` returns 200.
2. In a disposable project room, open **Lead & tasks → Configure lead**, select
   the published lead and permitted specialists, set the proposal limit
   (1–3), turn on **Enabled** (the per-room `RoomLeadPolicy.enabled` flag,
   default off), and save the policy revision.
3. Post a normal human-only message. Verify it creates no lead request,
   proposal, task or dispatch.
4. On a separate message, explicitly choose **Ask lead**. Verify the pinned
   lead handles it, any proposal is bounded and shown as untrusted text, and
   no task or specialist starts before human acceptance.
5. As the requester, accept one selected item. Verify exactly one linked task
   appears on the existing project board and in the room with canonical status
   and next actor. Retry the same decision (lost-response replay) and confirm
   no duplicate task or dispatch.
6. Let the task run. Confirm successful execution becomes **Waiting for
   review**, not **Done**. As the authorized reviewer, accept, request changes
   and cancel in separate cases; verify each room card follows the canonical
   task state.
7. With the outsider, a foreign organization/room/thread id, a same-room
   non-requester and a revoked member, try policy, proposal and task reads and
   acceptance. Verify refusal without private metadata leakage, and that
   private working chats and Inbox results never appear in room cards.
8. Race the same acceptance from two sessions of the requester; verify one
   task and one dispatch. Submit a stale policy/task revision; verify a
   conflict and no overwritten update.
9. Turn **Enabled** off. Verify new proposals and acceptance stop while
   already accepted tasks continue through their canonical lifecycle.

## Rollout and rollback

Enable lead policies per room after the subthreads dependency and normal release
gates pass. Start with manual acceptance only. Any future automatic handoff mode
requires an explicit room policy with budget, eligible agents and dispatch bounds.

Disabling lead routing stops new proposals and acceptance; it does not cancel or
delete already accepted tasks. Existing tasks continue through their canonical
lifecycle. Room cards remain readable where authorized, and a link can be
removed without deleting the underlying responsibility.

No migration number is reserved here. Published documentation, onboarding,
translations and dashboard/room activity integration belong to the implementation
PR, not this proposal-only repository note.
