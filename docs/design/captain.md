# Captain — design and phase status (repo only)

One Captain surface consolidating Overview, Today and Chat, inspired by
Capy Captains' patterns (long-lived captain, crew threads, a Needs-you
card, decision pills) with two deliberate differences: the Captain never
acts as its owner for whoever messages it (operator-only trust and
audience intersection stay), and it never auto-starts follow-up work —
it proposes, the person launches, until an approval dial exists.

Decisions (Sherman, 2 Jan 2027, Variant A "Captain + crew"): one Captain
per person per organization now, named Captains later; the name is
Captain; propose-first spawning; the chat board becomes a crew view
toggle later; rooms later; opt-in per organization, on for the T3
organization. There is no deployment identity in the code to default
only T3 on, so the flag defaults off everywhere and the T3 organization
is switched on in organization settings at deploy — auto-enabling the
deployment's default organization would also enable it on other
deployments of this fork.

## Phase 1 (this change)

- `/captain` beside Overview/Today/Chat; no navigation retirement.
- The Captain conversation is the Overview ongoing chat (same agent
  choice, same conversation); the crew tree reads the same items,
  grouped Needs you (waiting or stopped) → Working (running or open)
  → Done, topic group kept on the row, digest chips on top.
- Needs-you aggregation: tool and workflow approvals decided inline
  with the Inbox cards (arguments shown, audit unchanged, nothing
  auto-approved) plus waiting chat questions opening their thread
  beside the Captain. Workflow questions are counted and still answered
  in the Inbox.
- A crew thread opens beside the Captain on desktop; on a phone the
  Captain and Crew tabs both stay mounted.
- `organizations.captain_enabled` (migration `0529_captain_enabled`),
  Owner/Admin toggle in organization settings, audited
  `organization.captain_changed`; the nav entry and its needs-you count
  appear only where it is on.

## Later phases

- P2 crew ownership: spawn/lease/brief/report loop on the task leases,
  batch wake, promote/demote, drag existing chats into crew, named
  Captains, chat-board crew toggle.
- P3 limits and proposals: budget/concurrency/model allowlist with
  launch approval, alongside the approval-policy dial.
- P4 retirement: Today and Chat list fold in, redirects, nav cleanup,
  Inbox becomes audit/history. Rooms get a Captain participant after.
- Digest chips for Shared Memory changes and routine failures, and
  decision pills under the asking message, arrive with P2's report
  loop; the needs-you card sits above the conversation in P1 rather
  than above the composer.
