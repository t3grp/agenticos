# Meetings

Meetings lists upcoming events from a person's connected Google or Outlook
calendar, with the join link when the event carries one (Meet, Zoom, Teams or
another https link).

Detection only: AgenticOS does not join, record or transcribe a meeting.

## Turning it on

Two switches, both off by default:

1. An Owner or Admin turns on **Meetings** in the organization's settings.
2. Each person opens **Meetings** and switches on each connected calendar
   account they want read. The account must have been connected with calendar
   access; a mail-only account is refused with a reconnect message.

Switching an account off deletes the meetings it detected.

## What is read

Every five minutes, and on opt-in or **Sync now**, the next fourteen days of
the account's primary (Google) or default (Outlook) calendar, recurring events
expanded into occurrences. Cancelled, declined and all-day events are
skipped; solo events are kept. A meeting that stops appearing in the window
is marked cancelled; meetings that started more than seven days ago are
deleted. Only https join links are stored.

Meetings are visible to their owner alone, in the organization the account
was opted in under.
