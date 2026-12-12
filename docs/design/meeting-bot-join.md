# Meeting bot join: provider route (repo only)

Issue #457, slice 3. Slices 1-2 detect meetings and transcribe a recording a
person uploads. This slice sends a bot to a meeting its owner opted in, and
imports the bot's recording into slice 2's pipeline.

## The two routes

**Self-hosted join (Playwright/Chromium).** A browser we run opens the join
link, types a name, waits for admission, and captures tab audio. No
third-party processor and no per-hour fee, and the recording never leaves
the deployment. Against it: Meet, Zoom and Teams each change their join
flows, waiting-room and consent screens, and bot detection without notice;
a headless browser is routinely challenged or refused, Zoom's web client
needs its own SDK terms, and recording quality depends on keeping a real
browser alive per concurrent meeting. Every breakage is silent - the bot
simply is not in the meeting - and fixing it is a standing maintenance
commitment across three vendors. It also puts the deployment's IP and
browser fingerprint in every participant list.

**Provider API (Recall.ai-style).** One API creates a bot for a meeting URL
across Meet, Zoom and Teams; the provider owns the join flows, the waiting
room, and the recording, and reports the bot's life by signed webhook. The
cost is a per-recording-hour fee (confirm current pricing on the account;
nothing here hard-codes a price), a third-party processor holding the
recording until we import it, and an account per region. The interface is
small enough to leave: `MeetingBotProvider` is create, cancel, notice,
fetch recording.

**Decision: provider route**, behind the interface, with a fake provider
for proof. Self-hosted join stays possible later as another implementation
of the same interface if data residency ever rules a provider out; nothing
in the opt-in, webhook or import path would change.

## How it works

Three switches, all off by default: the organization's Meetings switch,
its bot switch with a provider account configured, and the meeting owner's
per-meeting opt-in with the consent attestation slice 2 uses. The bot is
sent two minutes before the meeting, joins under a display name that says
it records (`AgenticOS Notetaker (recording)` unless renamed, and a rename
without "record" in it gains the suffix), and posts the recording notice
in chat when admitted. Failure states are the owner's words: could not
join, waited in the waiting room and was not admitted (ten-minute timeout),
provider error, cancelled.

Webhooks are Svix-signed (`svix-id`, `svix-timestamp`, `svix-signature`,
HMAC-SHA256 over `{id}.{timestamp}.{body}` under the workspace secret,
five-minute window). A `recording.done` queues the import; the provider
recording id is unique on `meeting_recordings`, so a redelivered webhook
imports once. The import streams the file in under the same size cap as an
upload, sniffs its type, and creates the recording with `source="bot"` -
transcription, minutes, retention and deletion are slice 2's, unchanged.

Transcription stays the organization's speech-to-text pair. The
recommended default for meetings is Groq Whisper Large v3 Turbo
(`whisper-large-v3-turbo`, $0.04 per audio hour at the time of writing):
cheapest in the catalog by a wide margin and fast. It has no diarization;
when speaker labels matter, ElevenLabs Scribe is the catalog's diarization
route (slice 4: per-organization choice, labelled transcript and minutes,
speaker identity scoped to one transcription request).

## Live account setup (not done by this change)

1. Create a Recall.ai account in the region the organization chooses
   (`us-west-2`, `us-east-1`, `eu-central-1` or `ap-northeast-1`). The
   region is the data-residency decision: the account's keys and recordings
   live there, and a key from one region does not work in another. Pick it
   with the organization's residency requirement, not by latency alone.
2. In that region's dashboard, create an API key. In AgenticOS, store it as
   an organization-visible `api_key` vault secret with purpose `recall`,
   and name its id in Meetings -> Meeting bot. The key value never goes in
   settings, code or chat - the vault reference is the configuration.
3. In the Recall dashboard, add a webhook endpoint pointing at
   `https://<api-host>/api/v1/meetings/bot-webhook/<organization-id>`
   (the console shows the path), subscribed to bot lifecycle and
   `recording.done` / `recording.failed`. Copy the workspace webhook
   secret (`whsec_...`) into a second organization-visible `api_key`
   secret with purpose `recall`, and name its id beside the first.
4. Confirm the account's current per-hour bot pricing and recording
   retention with the provider, and set a billing alert. Recordings are
   imported promptly, but the provider holds its copy until its own
   retention deletes it - that window is part of the organization's data
   processing record, alongside the provider as a sub-processor.
5. Turn on Meetings, then the meeting bot, set region and bot name, and
   opt one test meeting in with only consenting participants. Check the
   participant list name, the chat notice, and that minutes land.

Until those steps are done the bot switch can be on but nothing joins:
opt-in is refused while the provider account is not configured.

## Proof without an account

`MEETING_BOT_FAKE_ENABLED=true` enables the fake provider: it joins
nothing, signs webhooks with a derived secret, and imports synthetic
audio. It proves schedule -> join -> webhook -> recording import end to
end, and is refused in settings and at join time while the flag is off.
