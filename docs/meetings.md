# Meetings

Meetings lists upcoming events from a person's connected Google or Outlook
calendar, with the join link when the event carries one (Meet, Zoom, Teams or
another https link).

A person can upload a recording they made themselves and have it
transcribed into minutes. An organization can also configure a meeting
bot that joins meetings their owner opts in.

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

## Recordings

A person can upload a recording they made themselves - MP3, WAV, M4A, OGG,
WebM or FLAC audio, or an MP4, WebM or MOV video whose audio track is used -
up to `MEETING_MAX_UPLOAD_SIZE_MB` (200 MiB by default). Uploading requires
attesting that everyone recorded consented to the recording and its
transcription; the attestation, who made it and the wording version are kept
on the recording.

Transcription uses the organization's speech-to-text provider, model and key,
chosen in the organization's voice settings; there is no default provider,
and uploads are refused until one is set up. The choice is the
organization's, and it is one choice for every meeting:

- **Groq Whisper Large v3 Turbo** is the recommended default for meetings:
  $0.04 per audio hour, the cheapest in the catalog, and fast. It does not
  identify speakers, so its transcript carries `[mm:ss]` time markers only.
- **ElevenLabs Scribe v3** (or v2) when speaker labels matter. The catalog
  marks it **Speaker labels** in the model picker, and a recording
  transcribed with it is badged the same way. Its transcript labels each
  stretch of speech - `[mm:ss] Speaker 1: ...` - speech it cannot attribute
  is `Unknown speaker`, and the minutes attribute decisions and actions to
  those labels. Labels are numbers, not names; nobody renames them yet.

Audio a provider accepts in one piece (25 MiB at most) goes as it is; longer
recordings and video are cut by ffmpeg into ten-minute segments, so the
worker image needs ffmpeg (the shipped backend image includes it). Each
segment's text - and its speaker segments, where there are any - is stored
as it lands, so a retry resumes instead of paying twice.

One limit to know before choosing Scribe for long meetings: a provider
diarizes one request at a time, so speaker identity does not carry across
the ten-minute segments. A recording sent in one piece has exact labels
throughout. A segmented one renumbers per segment - the same person may be
Speaker 1 in one segment and Speaker 3 in the next - rather than risk
merging two people under one label. The minutes are told this and never
merge labels.

When transcription finishes, the **Meeting minutes** system agent writes a
summary, decisions, actions with owners and dates where the transcript
states them, and open questions. On a speaker-labelled transcript, actions
carry the speaker label that took them on where no name was stated. The minutes stay on the recording, visible
to the uploader alone. An Owner or Admin can also name a Minutes table the
organization already keeps, with a mapping from roles (`title`, `date`,
`transcript`, `summary`, `actions`) to its column ids; minutes are then
upserted into that table, one record per recording, with the summary,
decisions and actions as the record's page body. Without a Minutes table the
recording says so and nothing is filed elsewhere.

Recording audio is kept for the organization's retention - 30 days by
default, set under **Meetings**; 0 deletes the audio as soon as its
transcript is stored. The uploader can delete the audio at any time after
transcription. Transcripts and minutes are kept either way.

## Meeting bot

An Owner or Admin can configure a meeting bot under **Meetings**: the
provider account (Recall.ai), its region, the bot's name, and the vault
secrets holding its API key and webhook secret, named by id. The bot is off
until that switch is on, and a person still opts each meeting in, attesting
everyone in it was told a bot will record and transcribe it.

The bot joins two minutes before the meeting under a name that says it
records, posts a recording notice in chat when admitted, and leaves if it
is not admitted from the waiting room within ten minutes. Its recording is
imported and transcribed like an upload, under the same retention. A bot
that could not join, was not admitted, or hit a provider error says so on
the meeting; cancelling before it joins sends nothing anywhere.
