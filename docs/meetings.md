# Meetings

Meetings lists upcoming events from a person's connected Google or Outlook
calendar, with the join link when the event carries one (Meet, Zoom, Teams or
another https link).

AgenticOS does not join or record a meeting. A person can upload a
recording they made themselves and have it transcribed into minutes.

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
on the recording. AgenticOS still never joins or records a meeting.

Transcription uses the organization's speech-to-text provider, model and key;
there is no default provider, and uploads are refused until one is set up.
Audio a provider accepts in one piece (25 MiB at most) goes as it is; longer
recordings and video are cut by ffmpeg into ten-minute segments, so the
worker image needs ffmpeg (the shipped backend image includes it). Each
segment's text is stored as it lands, so a retry resumes instead of paying
twice. The transcript carries `[mm:ss]` time markers and no speaker labels:
the transcription providers here do not identify speakers.

When transcription finishes, the **Meeting minutes** system agent writes a
summary, decisions, actions with owners and dates where the transcript
states them, and open questions. The minutes stay on the recording, visible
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
