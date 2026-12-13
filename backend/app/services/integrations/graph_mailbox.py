"""Read-only Microsoft Graph mailbox polling for workflows (#469).

This is the pull surface a document-intake workflow needs: an organization
application account (Entra app, vault-held secret, ``Mail.Read`` application
permission, one target mailbox) polled on the workflow's own cadence. It is
deliberately not the delegated Outlook product: no operation here can mark
mail read, move, delete, reply or send, because the operation set is an
allowlist of three reads and every request this module sends is a ``GET``
against a code-owned Graph path for the account's own mailbox.

Cursor contract: :func:`poll` returns messages and the cursor that resumes
after them together, and returns nothing on failure. The caller persists
``next_cursor`` only after it has durably registered the messages, so a
failed run redelivers instead of skipping mail; overlapping re-polls are
safe because every message and attachment carries a stable dedupe key.
"""

import base64
import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.core.exceptions import AuthorizationError, BadRequestError, ExternalServiceError

logger = logging.getLogger(__name__)

OPERATIONS = ("poll", "read_message", "fetch_attachment")
"""The whole surface. Anything else - every mailbox mutation included - is refused."""

REQUIRED_ROLE = "Mail.Read"
"""The least-privilege application permission; a broader role alone does not qualify."""

_API_BASE = "https://graph.microsoft.com/v1.0"
_TIMEOUT = httpx.Timeout(20.0)
_MAX_PAGES = 10
_MAX_ATTACHMENTS_LISTED = 100
_PREFER_IDS = 'IdType="ImmutableId"'
_SYNC_LOST = frozenset({"syncstatenotfound", "syncstateinvalid", "resyncrequired"})
_WELL_KNOWN_FOLDERS = frozenset(
    {
        "archive",
        "clutter",
        "conflicts",
        "conversationhistory",
        "deleteditems",
        "drafts",
        "inbox",
        "junkemail",
        "localfailures",
        "msgfolderroot",
        "outbox",
        "recoverableitemsdeletions",
        "scheduled",
        "searchfolders",
        "sentitems",
        "serverfailures",
        "syncissues",
    }
)
_SUMMARY_FIELDS = (
    "id,subject,from,toRecipients,receivedDateTime,hasAttachments,isDraft,"
    "internetMessageId,conversationId,bodyPreview"
)
_MESSAGE_FIELDS = _SUMMARY_FIELDS + ",body,importance,categories"


class GraphMailboxError(ExternalServiceError):
    """Graph refused or could not be reached; carries status, never provider text."""

    code = "GRAPH_MAILBOX_ERROR"

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        codes: tuple[str, ...] = (),
        retry_after: str | None = None,
    ) -> None:
        details: dict[str, object] = {}
        if status is not None:
            details["status"] = status
        if retry_after:
            details["retry_after"] = retry_after
        super().__init__(message=message, details=details)
        self.status = status
        self.codes = codes
        self.retryable = status is None or status == 429 or status >= 500


class AttachmentTooLargeError(GraphMailboxError):
    """The attachment is over the caller's byte limit; nothing was truncated."""

    code = "GRAPH_MAILBOX_ATTACHMENT_TOO_LARGE"

    def __init__(self, *, size: int | None, max_bytes: int) -> None:
        super().__init__(
            f"The attachment is larger than this step's limit of {max_bytes} bytes",
        )
        self.details = {"size": size, "max_bytes": max_bytes}
        self.retryable = False


def assert_read_only(operation: str) -> None:
    """Refuse any operation outside the read-only allowlist, mutations included."""
    if operation not in OPERATIONS:
        raise AuthorizationError(
            message=f"Microsoft Graph mailbox operation {operation!r} is not available; "
            "this connector is read-only"
        )


class MailboxScope(BaseModel):
    """What one poll may return, enforced here rather than by graph convention."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    folder: str = Field(
        default="inbox",
        min_length=1,
        max_length=512,
        title="Folder",
        description="A well-known folder name (inbox) or a path of display names (Inbox/Invoices).",
    )
    activation_from: datetime | None = Field(
        default=None,
        title="Read mail from",
        description=(
            "Only mail received at or after this moment is returned. Leave empty to "
            "baseline at the first poll and return only mail that arrives after it."
        ),
    )
    sender_contains: str = Field(
        default="",
        max_length=320,
        title="Sender contains",
        description="Only mail whose sender name or address contains this text.",
    )
    subject_contains: str = Field(
        default="",
        max_length=320,
        title="Subject contains",
        description="Only mail whose subject contains this text.",
    )


class AttachmentSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attachment_id: str
    dedupe_key: str
    name: str
    content_type: str
    size: int | None
    is_inline: bool


class MessageSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str
    dedupe_key: str
    internet_message_id: str
    conversation_id: str
    subject: str
    sender_name: str
    sender_address: str
    recipients: list[str]
    received_at: datetime | None
    has_attachments: bool
    body_preview: str


class MessageDetail(MessageSummary):
    body_text: str
    importance: str
    categories: list[str]
    attachments: list[AttachmentSummary]


class PollPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    messages: list[MessageSummary]
    next_cursor: str
    baseline: bool
    """True when this poll only established the starting position and returned no mail."""
    has_more: bool
    """True when a further poll with ``next_cursor`` has more of this batch to return."""


@dataclass(frozen=True, slots=True)
class FetchedAttachment:
    name: str
    content_type: str
    size: int
    data: bytes


class _Cursor(BaseModel):
    """The resumable position, bound to one mailbox and folder.

    ``link`` is Graph's own next/delta link, revalidated against the mailbox
    and folder before every use, so a cursor copied from another account or
    edited to point elsewhere is refused before a bearer token is sent.
    ``pending`` holds summaries already read past the delta link but not yet
    handed to a caller, so a bounded batch never skips the rest of a page.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    v: Literal[1] = 1
    mailbox: str
    folder: str
    folder_id: str
    link: str
    floor: datetime
    baseline: bool = False
    pending: list[MessageSummary] = Field(default_factory=list, max_length=500)


def _encode(cursor: _Cursor) -> str:
    raw = cursor.model_dump_json().encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode(raw: str, *, mailbox: str, folder: str) -> _Cursor:
    try:
        padded = raw + "=" * (-len(raw) % 4)
        cursor = _Cursor.model_validate_json(base64.urlsafe_b64decode(padded.encode()))
    except ValueError, ValidationError:
        raise BadRequestError(
            message="This mailbox cursor is unreadable; reset it to replay from the activation time"
        ) from None
    if cursor.mailbox.casefold() != mailbox.casefold() or cursor.folder != folder:
        raise BadRequestError(
            message="This mailbox cursor belongs to another mailbox or folder; reset it"
        )
    _checked_link(cursor.link, mailbox=mailbox, folder_id=cursor.folder_id)
    return cursor


def _delta_path(mailbox: str, folder_id: str) -> str:
    return f"/v1.0/users/{quote(mailbox, safe='')}/mailFolders/{quote(folder_id, safe='')}/messages/delta"


def _checked_link(link: str, *, mailbox: str, folder_id: str) -> str:
    parsed = urlsplit(link)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "graph.microsoft.com"
        or tuple(map(unquote, parsed.path.split("/")))
        != tuple(map(unquote, _delta_path(mailbox, folder_id).split("/")))
    ):
        raise BadRequestError(message="This mailbox cursor points outside its mailbox folder")
    return link


def _mailbox_base(mailbox: str) -> str:
    return f"{_API_BASE}/users/{quote(mailbox, safe='')}"


def _headers(token: SecretStr, *, prefer: str = _PREFER_IDS) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token.get_secret_value()}",
        "Accept": "application/json",
        "Prefer": prefer,
    }


def _error(response: httpx.Response) -> GraphMailboxError:
    codes: tuple[str, ...] = ()
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            codes = (error["code"].casefold(),)
    status = response.status_code
    if status == 429:
        message = "Microsoft Graph is throttling mailbox reads; retry after the pause it asked for"
    elif status in {401, 403}:
        message = (
            "Microsoft Graph refused this mailbox read; check the Mail.Read application "
            "permission, administrator consent and any mailbox access policy"
        )
    elif status == 404:
        message = "Microsoft Graph could not find this mailbox, folder, message or attachment"
    else:
        message = "Microsoft Graph refused this mailbox read"
    return GraphMailboxError(
        message,
        status=status,
        codes=codes,
        retry_after=response.headers.get("retry-after"),
    )


async def _get_json(
    client: httpx.AsyncClient,
    token: SecretStr,
    url: str,
    *,
    params: dict[str, str] | None = None,
    prefer: str = _PREFER_IDS,
) -> dict[str, object]:
    try:
        response = await client.get(url, headers=_headers(token, prefer=prefer), params=params)
    except httpx.HTTPError:
        raise GraphMailboxError("Microsoft Graph could not be reached") from None
    if not response.is_success:
        raise _error(response)
    try:
        body = response.json()
    except ValueError:
        raise GraphMailboxError("Microsoft Graph returned an unreadable response") from None
    if not isinstance(body, dict):
        raise GraphMailboxError("Microsoft Graph returned an unreadable response")
    return body


def _address(entry: object) -> tuple[str, str]:
    email = entry.get("emailAddress") if isinstance(entry, dict) else None
    if not isinstance(email, dict):
        return "", ""
    return str(email.get("name") or ""), str(email.get("address") or "")


def _received(item: dict[str, object]) -> datetime | None:
    raw = item.get("receivedDateTime")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _summary(mailbox: str, item: dict[str, object]) -> MessageSummary | None:
    identifier = item.get("id")
    if not isinstance(identifier, str) or not identifier or item.get("isDraft"):
        return None
    sender_name, sender_address = _address(item.get("from"))
    recipients = []
    raw_recipients = item.get("toRecipients")
    if isinstance(raw_recipients, list):
        for entry in raw_recipients:
            name, address = _address(entry)
            if address or name:
                recipients.append(f"{name} <{address}>" if name and address else address or name)
    return MessageSummary(
        message_id=identifier,
        dedupe_key=f"graph:{mailbox.casefold()}:{identifier}",
        internet_message_id=str(item.get("internetMessageId") or ""),
        conversation_id=str(item.get("conversationId") or ""),
        subject=str(item.get("subject") or ""),
        sender_name=sender_name,
        sender_address=sender_address,
        recipients=recipients,
        received_at=_received(item),
        has_attachments=bool(item.get("hasAttachments")),
        body_preview=str(item.get("bodyPreview") or ""),
    )


def _in_scope(scope: MailboxScope, message: MessageSummary, *, floor: datetime) -> bool:
    if message.received_at is None or message.received_at < floor:
        return False
    if scope.sender_contains:
        needle = scope.sender_contains.casefold()
        if (
            needle not in message.sender_name.casefold()
            and needle not in message.sender_address.casefold()
        ):
            return False
    return not (
        scope.subject_contains
        and scope.subject_contains.casefold() not in message.subject.casefold()
    )


def check_scope(scope: MailboxScope, message: MessageSummary) -> None:
    """Refuse a by-id read outside the declared scope window and filters."""
    floor = scope.activation_from or datetime.min.replace(tzinfo=UTC)
    if not _in_scope(scope, message, floor=floor):
        raise AuthorizationError(message="This message is outside this step's mailbox scope")


async def _folder_id(
    client: httpx.AsyncClient, token: SecretStr, *, mailbox: str, folder: str
) -> str:
    segments = [segment for segment in folder.split("/") if segment] or ["inbox"]
    base = _mailbox_base(mailbox)
    current: str | None = None
    for index, segment in enumerate(segments):
        if index == 0 and segment.casefold() in _WELL_KNOWN_FOLDERS:
            found = await _get_json(
                client,
                token,
                f"{base}/mailFolders/{segment.casefold()}",
                params={"$select": "id"},
            )
        else:
            parent = (
                f"{base}/mailFolders"
                if current is None
                else f"{base}/mailFolders/{quote(current, safe='')}/childFolders"
            )
            listing = await _get_json(
                client,
                token,
                parent,
                params={
                    "$filter": "displayName eq '" + segment.replace("'", "''") + "'",
                    "$select": "id",
                },
            )
            matches = listing.get("value")
            found = (
                matches[0]
                if isinstance(matches, list) and matches and isinstance(matches[0], dict)
                else {}
            )
        identifier = found.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise GraphMailboxError(
                "Microsoft Graph could not find this mailbox folder", status=404
            )
        current = identifier
    assert current is not None
    return current


def _first_delta(mailbox: str, folder_id: str, floor: datetime) -> str:
    stamp = floor.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = httpx.QueryParams(
        {"$select": _SUMMARY_FIELDS, "$filter": f"receivedDateTime ge {stamp}"}
    )
    return f"https://graph.microsoft.com{_delta_path(mailbox, folder_id)}?{params}"


def _cursor_hash(raw: str | None) -> str | None:
    return hashlib.sha256(raw.encode()).hexdigest()[:16] if raw else None


async def poll(
    token: SecretStr,
    *,
    mailbox: str,
    scope: MailboxScope,
    cursor: str | None,
    max_messages: int,
    connection_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> PollPage:
    """One bounded delta poll. On any failure this raises and no cursor moves.

    With no cursor and no ``activation_from`` the first poll only baselines:
    connecting a mailbox returns none of the mail already in it. With an
    activation time, a missing cursor replays from that moment, which is also
    what resetting a cursor means; dedupe keys make the replay safe.
    """
    assert_read_only("poll")
    started = now or datetime.now(UTC)
    stored = _decode(cursor, mailbox=mailbox, folder=scope.folder) if cursor else None
    if stored is not None and stored.pending:
        batch, rest = stored.pending[:max_messages], stored.pending[max_messages:]
        page = PollPage(
            messages=batch,
            next_cursor=_encode(stored.model_copy(update={"pending": rest})),
            baseline=False,
            has_more=bool(rest),
        )
        _audit_poll(connection_id, mailbox, cursor, page)
        return page

    async with httpx.AsyncClient(timeout=_TIMEOUT, transport=transport) as client:
        if stored is None:
            folder_id = await _folder_id(client, token, mailbox=mailbox, folder=scope.folder)
            floor = scope.activation_from or started
            baseline = scope.activation_from is None
            link = _first_delta(mailbox, folder_id, floor)
        else:
            folder_id, floor, baseline, link = (
                stored.folder_id,
                stored.floor,
                stored.baseline,
                stored.link,
            )
        collected: list[MessageSummary] = []
        seen: set[str] = set()
        restarted = False
        following: str | None = None
        for _page in range(_MAX_PAGES):
            try:
                body = await _get_json(
                    client, token, link, prefer=f"odata.maxpagesize=50, {_PREFER_IDS}"
                )
            except GraphMailboxError as exc:
                expired = exc.status == 410 or bool(_SYNC_LOST.intersection(exc.codes))
                if not expired or restarted or stored is None:
                    _audit_poll_error(connection_id, mailbox, cursor, exc)
                    raise
                # Graph dropped the sync state. Replay from the floor instead
                # of skipping: dedupe keys absorb what was already registered.
                restarted = True
                collected, seen = [], set()
                link = _first_delta(mailbox, folder_id, floor)
                continue
            values = body.get("value")
            if not isinstance(values, list):
                raise GraphMailboxError("Microsoft Graph did not return a message list")
            if not baseline:
                for item in values:
                    if not isinstance(item, dict) or "@removed" in item:
                        continue
                    summary = _summary(mailbox, item)
                    if (
                        summary is not None
                        and summary.message_id not in seen
                        and _in_scope(scope, summary, floor=floor)
                    ):
                        seen.add(summary.message_id)
                        collected.append(summary)
            next_link = body.get("@odata.nextLink")
            delta_link = body.get("@odata.deltaLink")
            following = next_link if isinstance(next_link, str) and next_link else None
            final = delta_link if isinstance(delta_link, str) and delta_link else None
            link = following or final or ""
            if following is None:
                break
        if not link:
            raise GraphMailboxError("Microsoft Graph did not return a resume cursor")
        _checked_link(link, mailbox=mailbox, folder_id=folder_id)
    batch, rest = collected[:max_messages], collected[max_messages:]
    page = PollPage(
        messages=batch,
        next_cursor=_encode(
            _Cursor(
                mailbox=mailbox,
                folder=scope.folder,
                folder_id=folder_id,
                link=link,
                floor=floor,
                baseline=baseline and following is not None,
                pending=rest,
            )
        ),
        baseline=baseline,
        has_more=bool(rest) or following is not None,
    )
    _audit_poll(connection_id, mailbox, cursor, page)
    return page


def _audit_poll(
    connection_id: str | None, mailbox: str, cursor: str | None, page: PollPage
) -> None:
    logger.info(
        "graph_mailbox_poll",
        extra={
            "connection_id": connection_id,
            "mailbox": mailbox,
            "cursor_before": _cursor_hash(cursor),
            "cursor_after": _cursor_hash(page.next_cursor),
            "message_count": len(page.messages),
            "baseline": page.baseline,
            "has_more": page.has_more,
        },
    )


def _audit_poll_error(
    connection_id: str | None, mailbox: str, cursor: str | None, exc: GraphMailboxError
) -> None:
    logger.info(
        "graph_mailbox_poll_failed",
        extra={
            "connection_id": connection_id,
            "mailbox": mailbox,
            "cursor_before": _cursor_hash(cursor),
            "status": exc.status,
            "retryable": exc.retryable,
        },
    )


async def read_message(
    token: SecretStr,
    *,
    mailbox: str,
    message_id: str,
    connection_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> MessageDetail:
    """One message's metadata, text body and attachment list. Reads only."""
    assert_read_only("read_message")
    base = f"{_mailbox_base(mailbox)}/messages/{quote(message_id, safe='')}"
    async with httpx.AsyncClient(timeout=_TIMEOUT, transport=transport) as client:
        item = await _get_json(
            client,
            token,
            base,
            params={"$select": _MESSAGE_FIELDS},
            prefer=f'outlook.body-content-type="text", {_PREFER_IDS}',
        )
        summary = _summary(mailbox, item)
        if summary is None:
            raise GraphMailboxError("Microsoft Graph returned no readable message", status=404)
        attachments: list[AttachmentSummary] = []
        if summary.has_attachments:
            listing = await _get_json(
                client,
                token,
                f"{base}/attachments",
                params={"$select": "id,name,contentType,size,isInline"},
            )
            values = listing.get("value")
            if isinstance(values, list):
                for entry in values[:_MAX_ATTACHMENTS_LISTED]:
                    parsed = _attachment_summary(mailbox, message_id, entry)
                    if parsed is not None:
                        attachments.append(parsed)
    body = item.get("body")
    raw_categories = item.get("categories")
    detail = MessageDetail(
        **summary.model_dump(),
        body_text=str(body.get("content") or "") if isinstance(body, dict) else "",
        importance=str(item.get("importance") or "normal"),
        categories=[
            one
            for one in (raw_categories if isinstance(raw_categories, list) else [])
            if isinstance(one, str)
        ],
        attachments=attachments,
    )
    logger.info(
        "graph_mailbox_read_message",
        extra={
            "connection_id": connection_id,
            "mailbox": mailbox,
            "attachment_count": len(attachments),
        },
    )
    return detail


def _attachment_summary(mailbox: str, message_id: str, entry: object) -> AttachmentSummary | None:
    if not isinstance(entry, dict):
        return None
    identifier = entry.get("id")
    if not isinstance(identifier, str) or not identifier:
        return None
    if entry.get("@odata.type", "#microsoft.graph.fileAttachment") != (
        "#microsoft.graph.fileAttachment"
    ):
        return None
    size = entry.get("size")
    return AttachmentSummary(
        attachment_id=identifier,
        dedupe_key=f"graph:{mailbox.casefold()}:{message_id}:{identifier}",
        name=str(entry.get("name") or ""),
        content_type=str(entry.get("contentType") or "application/octet-stream"),
        size=size if isinstance(size, int) else None,
        is_inline=bool(entry.get("isInline")),
    )


async def fetch_attachment(
    token: SecretStr,
    *,
    mailbox: str,
    message_id: str,
    attachment_id: str,
    max_bytes: int,
    connection_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchedAttachment:
    """One file attachment's exact bytes, or an explicit oversize failure.

    The declared size is checked before downloading and the stream is capped
    while reading, so an oversized attachment is never truncated into a
    plausible-looking partial file for a downstream scan or parser.
    """
    assert_read_only("fetch_attachment")
    base = (
        f"{_mailbox_base(mailbox)}/messages/{quote(message_id, safe='')}"
        f"/attachments/{quote(attachment_id, safe='')}"
    )
    async with httpx.AsyncClient(timeout=_TIMEOUT, transport=transport) as client:
        metadata = await _get_json(
            client,
            token,
            base,
            params={"$select": "id,name,contentType,size,isInline"},
        )
        summary = _attachment_summary(mailbox, message_id, metadata)
        if summary is None:
            raise GraphMailboxError("This attachment has no file bytes to fetch", status=404)
        if summary.size is not None and summary.size > max_bytes:
            raise AttachmentTooLargeError(size=summary.size, max_bytes=max_bytes)
        data = bytearray()
        try:
            async with client.stream("GET", f"{base}/$value", headers=_headers(token)) as response:
                if not response.is_success:
                    await response.aread()
                    raise _error(response)
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise AttachmentTooLargeError(size=None, max_bytes=max_bytes)
        except httpx.HTTPError:
            raise GraphMailboxError("Microsoft Graph could not be reached") from None
    if summary.size is not None and len(data) != summary.size:
        raise GraphMailboxError(
            "Microsoft Graph returned a different number of attachment bytes than it declared"
        )
    logger.info(
        "graph_mailbox_fetch_attachment",
        extra={
            "connection_id": connection_id,
            "mailbox": mailbox,
            "byte_size": len(data),
        },
    )
    return FetchedAttachment(
        name=summary.name,
        content_type=summary.content_type,
        size=len(data),
        data=bytes(data),
    )


def cursor_fingerprint(raw: str | None) -> str | None:
    """A short non-reversible name for a cursor, for logs and audit output."""
    return _cursor_hash(raw)
