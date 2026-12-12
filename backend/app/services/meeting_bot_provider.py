"""Meeting-bot providers: the join, notice and recording seam (#457, slice 3).

One interface, two implementations. `RecallProvider` speaks the Recall.ai
shape - create a bot for a meeting URL, it joins under a display name that
says it records, webhooks report its life, and the recording is fetched back
as a file. `FakeProvider` joins nothing and hands back synthetic audio; it
exists so the schedule -> join -> webhook -> import path can be proven
without a live account, and the service refuses it unless the deployment
opts in (`MEETING_BOT_FAKE_ENABLED`).

Credentials arrive as values the caller unsealed from the organization's
vault for this one use; nothing here stores or logs them. Webhook bodies are
believed only after their Svix signature holds: HMAC-SHA256 over
``{id}.{timestamp}.{body}`` under the workspace secret (``whsec_`` plus
base64), compared in constant time, with a five-minute timestamp window.
"""

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import uuid4

import httpx

BotProviderName = Literal["recall", "fake"]
RECALL_REGIONS = ("us-west-2", "us-east-1", "eu-central-1", "ap-northeast-1")
"""Recall deployments; the region is part of the account, and its keys and
recordings live there, so the organization chooses it explicitly."""

WAITING_ROOM_TIMEOUT_SECONDS = 600
"""How long a bot waits to be admitted before it leaves and says so."""

WEBHOOK_TOLERANCE_SECONDS = 300

ProviderFailure = Literal["join_failed", "waiting_room_timeout", "provider_error"]


class BotProviderError(Exception):
    """A provider call failed in a way the meeting owner can be told about."""

    def __init__(self, failure: ProviderFailure, message: str) -> None:
        super().__init__(message)
        self.failure = failure
        self.message = message


@dataclass(frozen=True)
class BotJoinRequest:
    meeting_url: str
    bot_name: str
    notice: str
    join_at: datetime
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class BotJoinResult:
    provider_bot_id: str


@dataclass(frozen=True)
class BotRecordingFile:
    filename: str
    mime_type: str
    chunks: AsyncIterator[bytes]


@dataclass(frozen=True)
class BotEvent:
    """One webhook, reduced to what the bot row needs."""

    kind: Literal[
        "joining",
        "waiting_room",
        "recording",
        "recording_ready",
        "join_failed",
        "waiting_room_timeout",
        "provider_error",
        "cancelled",
        "ignored",
    ]
    provider_bot_id: str
    provider_recording_id: str | None = None
    reason: str | None = None


class MeetingBotProvider(Protocol):
    """What a meeting-bot provider must do; nothing here records by itself."""

    name: BotProviderName

    async def create_bot(self, request: BotJoinRequest) -> BotJoinResult: ...

    async def cancel_bot(self, provider_bot_id: str) -> None: ...

    async def send_notice(self, provider_bot_id: str, notice: str) -> None: ...

    async def fetch_recording(self, provider_bot_id: str) -> BotRecordingFile: ...


def verify_webhook_signature(
    secret: str,
    *,
    message_id: str,
    timestamp: str,
    signature: str,
    body: bytes,
    now: float | None = None,
) -> bool:
    """Whether a Svix-shaped webhook signature holds for this raw body.

    The secret is `whsec_` plus base64 (a bare base64 secret is also taken,
    as some dashboards show it that way). The header carries space-separated
    `v1,<base64>` entries; any one matching is enough, which is how secret
    rotation overlaps. Nothing in the body is read before this holds.
    """
    if not secret or not message_id or not timestamp or not signature:
        return False
    try:
        stamp = int(timestamp)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - stamp) > WEBHOOK_TOLERANCE_SECONDS:
        return False
    key_text = secret.removeprefix("whsec_")
    try:
        key = base64.b64decode(key_text, validate=True)
    except (binascii.Error, ValueError):
        return False
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    for entry in signature.split():
        version, _, value = entry.partition(",")
        if version == "v1" and value and secrets.compare_digest(value, expected):
            return True
    return False


def sign_webhook(secret: str, *, message_id: str, timestamp: int, body: bytes) -> str:
    """The `v1,...` header for a body - the fake provider's webhook, and tests."""
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{message_id}.{timestamp}.".encode() + body
    digest = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return f"v1,{digest}"


def parse_bot_event(payload: dict[str, object]) -> BotEvent:
    """One provider webhook as a `BotEvent`; unknown shapes are ignored.

    Recall sends `bot.*` lifecycle events and `recording.done` /
    `recording.failed`, with the bot (and recording) under `data`. A status
    code naming the waiting room, a join failure or a fatal error maps to
    the failure the owner sees; anything unrecognised changes nothing.
    """
    event = str(payload.get("event") or "")
    data = payload.get("data")
    data = data if isinstance(data, dict) else {}
    bot = data.get("bot")
    bot = bot if isinstance(bot, dict) else {}
    recording = data.get("recording")
    recording = recording if isinstance(recording, dict) else {}
    bot_id = str(bot.get("id") or data.get("bot_id") or "")
    recording_id = str(recording.get("id") or "") or None
    status = data.get("status")
    code = ""
    if isinstance(status, dict):
        code = str(status.get("code") or "")
    code = code or str(data.get("status_code") or "")
    reason = _event_reason(data, status)

    if event in ("recording.done", "bot.done") and recording_id:
        return BotEvent("recording_ready", bot_id, recording_id)
    if event == "recording.done":
        # No recording id named: the bot id still keys the import, which
        # fetches whatever recording the provider holds for it.
        return BotEvent("recording_ready", bot_id, bot_id)
    if event in ("recording.failed", "bot.fatal", "bot.error"):
        return BotEvent(_failure_kind(code), bot_id, recording_id, reason)
    if "waiting_room" in code or event == "bot.in_waiting_room":
        if "timeout" in code or "timed_out" in code:
            return BotEvent("waiting_room_timeout", bot_id, recording_id, reason)
        return BotEvent("waiting_room", bot_id, recording_id)
    if code in ("joining_call", "in_waiting_room") or event in (
        "bot.joining_call",
        "bot.in_waiting_room",
    ):
        return BotEvent("joining", bot_id, recording_id)
    if code in ("in_call_recording", "in_call_not_recording") or event in (
        "bot.in_call_recording",
        "bot.in_call_not_recording",
    ):
        return BotEvent("recording", bot_id, recording_id)
    if "join" in code and ("fail" in code or "error" in code):
        return BotEvent("join_failed", bot_id, recording_id, reason)
    if code in ("call_ended", "done", "recording_done"):
        return BotEvent("recording_ready", bot_id, recording_id or bot_id)
    if code in ("fatal", "error") or event == "bot.status_change" and "fail" in code:
        return BotEvent(_failure_kind(code), bot_id, recording_id, reason)
    return BotEvent("ignored", bot_id, recording_id)


def _failure_kind(code: str) -> Literal["join_failed", "waiting_room_timeout", "provider_error"]:
    if "waiting_room" in code:
        return "waiting_room_timeout"
    if "join" in code:
        return "join_failed"
    return "provider_error"


def _event_reason(data: dict[str, object], status: object) -> str | None:
    """A short provider reason, never a URL or a payload dump."""
    for source in (status, data):
        if isinstance(source, dict):
            for key in ("sub_code", "message", "reason"):
                value = source.get(key)
                if isinstance(value, str) and value and "://" not in value:
                    return value[:200]
    return None


class RecallProvider:
    """Recall.ai: one regional deployment, token auth, Svix webhooks."""

    name: BotProviderName = "recall"

    def __init__(self, *, api_key: str, region: str) -> None:
        if region not in RECALL_REGIONS:
            raise BotProviderError("provider_error", f"Unknown Recall region: {region}")
        self._api_key = api_key
        self._base = f"https://{region}.recall.ai/api/v1"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Token {self._api_key}", "Content-Type": "application/json"}

    async def _call(
        self, method: str, path: str, payload: dict[str, object] | None = None
    ) -> dict[str, object]:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.request(
                    method, f"{self._base}{path}", headers=self._headers(), json=payload
                )
        except httpx.HTTPError as exc:
            raise BotProviderError(
                "provider_error", "The meeting bot provider could not be reached."
            ) from exc
        if response.status_code >= 400:
            # The provider's body can echo the meeting URL; it stays unread.
            failure: ProviderFailure = (
                "join_failed" if response.status_code in (400, 404, 422) else "provider_error"
            )
            raise BotProviderError(
                failure, f"The meeting bot provider refused the request ({response.status_code})."
            )
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    async def create_bot(self, request: BotJoinRequest) -> BotJoinResult:
        data = await self._call(
            "POST",
            "/bot/",
            {
                "meeting_url": request.meeting_url,
                "bot_name": request.bot_name,
                "join_at": request.join_at.astimezone(UTC).isoformat(),
                "metadata": request.metadata,
                "automatic_leave": {
                    "waiting_room_timeout": WAITING_ROOM_TIMEOUT_SECONDS,
                    "noone_joined_timeout": WAITING_ROOM_TIMEOUT_SECONDS,
                },
                # No provider transcript: slice 2 transcribes, so the
                # organization's speech-to-text pair (and key) is the one used.
            },
        )
        bot_id = str(data.get("id") or "")
        if not bot_id:
            raise BotProviderError("provider_error", "The provider named no bot.")
        return BotJoinResult(provider_bot_id=bot_id)

    async def cancel_bot(self, provider_bot_id: str) -> None:
        await self._call("POST", f"/bot/{provider_bot_id}/leave_call/")

    async def send_notice(self, provider_bot_id: str, notice: str) -> None:
        await self._call(
            "POST", f"/bot/{provider_bot_id}/send_chat_message/", {"message": notice}
        )

    async def fetch_recording(self, provider_bot_id: str) -> BotRecordingFile:
        data = await self._call("GET", f"/bot/{provider_bot_id}/")
        url, mime_type, filename = _recording_download(data)
        if url is None:
            raise BotProviderError(
                "provider_error", "The provider holds no recording for this bot yet."
            )

        async def chunks() -> AsyncIterator[bytes]:
            try:
                async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
                    async with client.stream("GET", url) as response:
                        if response.status_code >= 400:
                            raise BotProviderError(
                                "provider_error",
                                "The recording could not be downloaded from the provider.",
                            )
                        async for chunk in response.aiter_bytes(1024 * 1024):
                            yield chunk
            except httpx.HTTPError as exc:
                raise BotProviderError(
                    "provider_error", "The recording could not be downloaded from the provider."
                ) from exc

        return BotRecordingFile(filename=filename, mime_type=mime_type, chunks=chunks())


def _recording_download(data: dict[str, object]) -> tuple[str | None, str, str]:
    """The mixed audio (else video) download in a bot read, https only.

    The URL is pre-signed and short-lived: it is used for this one download
    and never stored or logged.
    """
    recordings = data.get("recordings")
    if not isinstance(recordings, list):
        return None, "", ""
    for recording in recordings:
        if not isinstance(recording, dict):
            continue
        shortcuts = recording.get("media_shortcuts")
        if not isinstance(shortcuts, dict):
            continue
        for key, mime_type, filename in (
            ("audio_mixed", "audio/mpeg", "meeting.mp3"),
            ("video_mixed", "video/mp4", "meeting.mp4"),
        ):
            shortcut = shortcuts.get(key)
            if not isinstance(shortcut, dict):
                continue
            inner = shortcut.get("data")
            if not isinstance(inner, dict):
                continue
            url = inner.get("download_url")
            if isinstance(url, str) and url.startswith("https://"):
                return url, mime_type, filename
    return None, "", ""


# A second of silence as a WAV, built rather than stored: the fake recording
# the import pipeline transcribes in proof, with no meeting behind it.
def _synthetic_wav() -> bytes:
    import struct

    sample_rate = 8000
    frames = b"\x00\x00" * sample_rate
    header = b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt "
    header += struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
    header += b"data" + struct.pack("<I", len(frames))
    return header + frames


class FakeProvider:
    """Joins nothing. For proof and staging checks, never a real meeting."""

    name: BotProviderName = "fake"

    def __init__(self) -> None:
        self.created: list[BotJoinRequest] = []
        self.notices: list[tuple[str, str]] = []
        self.cancelled: list[str] = []

    async def create_bot(self, request: BotJoinRequest) -> BotJoinResult:
        self.created.append(request)
        return BotJoinResult(provider_bot_id=f"fake-{uuid4()}")

    async def cancel_bot(self, provider_bot_id: str) -> None:
        self.cancelled.append(provider_bot_id)

    async def send_notice(self, provider_bot_id: str, notice: str) -> None:
        self.notices.append((provider_bot_id, notice))

    async def fetch_recording(self, provider_bot_id: str) -> BotRecordingFile:
        audio = _synthetic_wav()

        async def chunks() -> AsyncIterator[bytes]:
            yield audio

        return BotRecordingFile(filename="meeting.wav", mime_type="audio/wav", chunks=chunks())

    def webhook(
        self, *, secret: str, provider_bot_id: str, event: str = "recording.done"
    ) -> tuple[bytes, dict[str, str]]:
        """One signed webhook body and its headers, as the provider sends it."""
        body = json.dumps(
            {
                "event": event,
                "data": {
                    "bot": {"id": provider_bot_id},
                    "recording": {"id": f"{provider_bot_id}-recording"},
                },
            }
        ).encode()
        message_id = f"msg_{uuid4().hex}"
        timestamp = int(datetime.now(UTC).timestamp())
        headers = {
            "svix-id": message_id,
            "svix-timestamp": str(timestamp),
            "svix-signature": sign_webhook(
                secret, message_id=message_id, timestamp=timestamp, body=body
            ),
        }
        return body, headers
