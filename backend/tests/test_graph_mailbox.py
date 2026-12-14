"""#469: read-only Graph mailbox polling against a synthetic tenant double.

No live tenant is contacted. The double records every request so the tests
can prove the surface only ever sends GETs to the account's own mailbox.
"""

from datetime import UTC, datetime
from urllib.parse import unquote

import httpx
import pytest
from pydantic import SecretStr

from app.core.exceptions import AuthorizationError, BadRequestError
from app.services.integrations import graph_mailbox
from app.services.integrations.graph_mailbox import (
    AttachmentTooLargeError,
    GraphMailboxError,
    MailboxScope,
)

pytestmark = pytest.mark.anyio

TOKEN = SecretStr("synthetic-token")
MAILBOX = "intake@example.com"
FOLDER_ID = "folder-inbox-id"
ACTIVATION = datetime(2026, 12, 1, tzinfo=UTC)


def message(
    identifier: str, *, received: str, subject: str = "Invoice", sender: str = "ap@vendor.example"
):
    return {
        "id": identifier,
        "subject": subject,
        "from": {"emailAddress": {"name": "Vendor AP", "address": sender}},
        "toRecipients": [{"emailAddress": {"name": "Intake", "address": MAILBOX}}],
        "receivedDateTime": received,
        "hasAttachments": True,
        "isDraft": False,
        "internetMessageId": f"<{identifier}@vendor.example>",
        "conversationId": "conv-1",
        "bodyPreview": "Please find attached",
    }


class GraphDouble:
    """A minimal Graph: folder lookup, message delta, message and attachment reads."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.messages = [
            message("m1", received="2026-12-02T09:00:00Z"),
            message("m2", received="2026-12-03T09:00:00Z", subject="Statement"),
        ]
        self.delta_round = 0
        self.fail_next_delta: int | None = None
        self.attachment = b"%PDF-1.7 synthetic invoice bytes"
        self.attachment_size: int | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = unquote(request.url.path)
        assert request.headers["authorization"] == "Bearer synthetic-token"
        if path == f"/v1.0/users/{MAILBOX}/mailFolders/inbox":
            return httpx.Response(200, json={"id": FOLDER_ID})
        if path == f"/v1.0/users/{MAILBOX}/mailFolders/{FOLDER_ID}/messages/delta":
            return self._delta(request)
        if path == f"/v1.0/users/{MAILBOX}/messages/m1":
            body = message("m1", received="2026-12-02T09:00:00Z")
            body.update(
                {
                    "body": {"contentType": "text", "content": "Invoice attached."},
                    "importance": "normal",
                    "categories": ["intake"],
                }
            )
            return httpx.Response(200, json=body)
        if path == f"/v1.0/users/{MAILBOX}/messages/m1/attachments":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "@odata.type": "#microsoft.graph.fileAttachment",
                            "id": "a1",
                            "name": "invoice.pdf",
                            "contentType": "application/pdf",
                            "size": len(self.attachment),
                            "isInline": False,
                        },
                        {
                            "@odata.type": "#microsoft.graph.itemAttachment",
                            "id": "a2",
                            "name": "forwarded",
                            "contentType": "message/rfc822",
                            "size": 10,
                            "isInline": False,
                        },
                    ]
                },
            )
        if path == f"/v1.0/users/{MAILBOX}/messages/m1/attachments/a1":
            return httpx.Response(
                200,
                json={
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "id": "a1",
                    "name": "invoice.pdf",
                    "contentType": "application/pdf",
                    "size": self.attachment_size
                    if self.attachment_size is not None
                    else len(self.attachment),
                    "isInline": False,
                },
            )
        if path == f"/v1.0/users/{MAILBOX}/messages/m1/attachments/a1/$value":
            return httpx.Response(200, content=self.attachment)
        return httpx.Response(404, json={"error": {"code": "ErrorItemNotFound"}})

    def _delta(self, request: httpx.Request) -> httpx.Response:
        if self.fail_next_delta is not None:
            status, self.fail_next_delta = self.fail_next_delta, None
            headers = {"retry-after": "30"} if status == 429 else {}
            return httpx.Response(
                status, json={"error": {"code": "TooManyRequests"}}, headers=headers
            )
        self.delta_round += 1
        link = (
            f"https://graph.microsoft.com/v1.0/users/{MAILBOX}"
            f"/mailFolders/{FOLDER_ID}/messages/delta?$deltatoken=round{self.delta_round}"
        )
        if "$deltatoken" not in request.url.query.decode():
            return httpx.Response(200, json={"value": self.messages, "@odata.deltaLink": link})
        return httpx.Response(200, json={"value": [], "@odata.deltaLink": link})


async def poll(double: GraphDouble, cursor: str | None, scope: MailboxScope | None = None, **kw):
    return await graph_mailbox.poll(
        TOKEN,
        mailbox=MAILBOX,
        scope=scope or MailboxScope(activation_from=ACTIVATION),
        cursor=cursor,
        max_messages=kw.get("max_messages", 50),
        transport=double.transport(),
        now=datetime(2026, 12, 14, tzinfo=UTC),
    )


async def test_delta_poll_returns_new_then_none_and_reset_replays_with_stable_keys():
    double = GraphDouble()
    first = await poll(double, None)
    assert [m.message_id for m in first.messages] == ["m1", "m2"]
    assert first.messages[0].dedupe_key == f"graph:{MAILBOX}:m1"
    assert not first.baseline and not first.has_more

    second = await poll(double, first.next_cursor)
    assert second.messages == []

    replay = await poll(double, None)
    assert [m.dedupe_key for m in replay.messages] == [m.dedupe_key for m in first.messages]
    assert all(request.method == "GET" for request in double.requests)


async def test_first_poll_without_activation_baselines_quietly():
    double = GraphDouble()
    page = await poll(double, None, scope=MailboxScope())
    assert page.baseline and page.messages == []
    following = await poll(double, page.next_cursor, scope=MailboxScope())
    assert following.messages == [] and not following.baseline


async def test_scope_filters_and_activation_window_are_enforced():
    double = GraphDouble()
    double.messages.append(message("m0", received="2026-11-01T09:00:00Z", subject="Invoice old"))
    double.messages.append(
        message("m3", received="2026-12-04T09:00:00Z", subject="Invoice", sender="x@other.example")
    )
    page = await poll(
        double,
        None,
        scope=MailboxScope(
            activation_from=ACTIVATION,
            sender_contains="vendor.example",
            subject_contains="invoice",
        ),
    )
    assert [m.message_id for m in page.messages] == ["m1"]


async def test_bounded_batch_keeps_the_rest_pending_in_the_cursor():
    double = GraphDouble()
    first = await poll(double, None, max_messages=1)
    assert [m.message_id for m in first.messages] == ["m1"] and first.has_more
    second = await poll(double, first.next_cursor, max_messages=1)
    assert [m.message_id for m in second.messages] == ["m2"] and not second.has_more


async def test_failure_mid_poll_raises_and_the_cursor_does_not_advance():
    double = GraphDouble()
    first = await poll(double, None)
    double.fail_next_delta = 429
    with pytest.raises(GraphMailboxError) as caught:
        await poll(double, first.next_cursor)
    assert caught.value.retryable and (caught.value.details or {})["retry_after"] == "30"
    # The caller's stored cursor is untouched, so the retry resumes from it.
    retry = await poll(double, first.next_cursor)
    assert retry.messages == []


async def test_expired_delta_replays_from_the_floor_instead_of_skipping():
    double = GraphDouble()
    first = await poll(double, None)
    double.fail_next_delta = 410
    replay = await poll(double, first.next_cursor)
    assert [m.message_id for m in replay.messages] == ["m1", "m2"]


async def test_cursor_for_another_mailbox_or_folder_is_refused_before_any_request():
    double = GraphDouble()
    first = await poll(double, None)
    requests = len(double.requests)
    with pytest.raises(BadRequestError):
        await graph_mailbox.poll(
            TOKEN,
            mailbox="other@example.com",
            scope=MailboxScope(activation_from=ACTIVATION),
            cursor=first.next_cursor,
            max_messages=50,
            transport=double.transport(),
        )
    with pytest.raises(BadRequestError):
        await poll(
            double,
            first.next_cursor,
            scope=MailboxScope(folder="archive", activation_from=ACTIVATION),
        )
    with pytest.raises(BadRequestError):
        await poll(double, "not-a-cursor")
    assert len(double.requests) == requests


async def test_read_message_returns_body_and_file_attachments_only():
    double = GraphDouble()
    detail = await graph_mailbox.read_message(
        TOKEN, mailbox=MAILBOX, message_id="m1", transport=double.transport()
    )
    assert detail.body_text == "Invoice attached."
    assert [a.attachment_id for a in detail.attachments] == ["a1"]
    assert detail.attachments[0].dedupe_key == f"graph:{MAILBOX}:m1:a1"
    assert all(request.method == "GET" for request in double.requests)


async def test_attachment_fetch_is_byte_identical_and_oversize_fails_explicitly():
    double = GraphDouble()
    fetched = await graph_mailbox.fetch_attachment(
        TOKEN,
        mailbox=MAILBOX,
        message_id="m1",
        attachment_id="a1",
        max_bytes=1024,
        transport=double.transport(),
    )
    assert fetched.data == double.attachment
    assert (fetched.name, fetched.content_type, fetched.size) == (
        "invoice.pdf",
        "application/pdf",
        len(double.attachment),
    )
    with pytest.raises(AttachmentTooLargeError):
        await graph_mailbox.fetch_attachment(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            attachment_id="a1",
            max_bytes=4,
            transport=double.transport(),
        )
    # A size Graph understates is caught by the streaming cap, not truncated.
    double.attachment_size = 4
    with pytest.raises(AttachmentTooLargeError):
        await graph_mailbox.fetch_attachment(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            attachment_id="a1",
            max_bytes=8,
            transport=double.transport(),
        )


@pytest.mark.parametrize(
    "operation",
    ["send", "reply", "move", "delete", "mark_read", "create_draft", ""],
)
def test_no_mailbox_mutation_is_reachable(operation: str):
    with pytest.raises(AuthorizationError):
        graph_mailbox.assert_read_only(operation)
    for allowed in graph_mailbox.OPERATIONS:
        graph_mailbox.assert_read_only(allowed)


def test_node_catalog_surface_is_read_only_and_ships_disabled():
    from app.core.config import settings
    from app.workflows._registry import all_node_definitions

    # Enablement is the organization's parameter, never a deployment flag.
    assert not hasattr(settings, "WORKFLOW_GRAPH_MAILBOX_ENABLED")

    nodes = {d.id: d for d in all_node_definitions() if d.id.startswith("graph_mailbox.")}
    assert set(nodes) == {
        "graph_mailbox.poll",
        "graph_mailbox.read_message",
        "graph_mailbox.fetch_attachment",
    }
    assert nodes["graph_mailbox.poll"].effect_kind == "read"
    assert nodes["graph_mailbox.read_message"].effect_kind == "read"
    # Fetch stores a run file; the mailbox itself is still only read.
    assert nodes["graph_mailbox.fetch_attachment"].retry_guarantee == "at_least_once"
    assert all(d.available is None for d in nodes.values())
    assert all(d.available_for_organization is not None for d in nodes.values())


class _OrgDb:
    """The one read enablement makes: the organization row by id."""

    def __init__(self, enabled: bool | None) -> None:
        self.enabled = enabled

    async def get(self, _model, _organization_id):
        if self.enabled is None:
            return None
        from types import SimpleNamespace

        return SimpleNamespace(
            graph_mailbox_enabled=self.enabled, malware_scan=None, tailscale_enabled=False
        )


async def test_enablement_is_the_organizations_own_parameter():
    from uuid import uuid4

    from app.workflows.nodes.graph_mailbox._handler import available_for_organization

    assert await available_for_organization(_OrgDb(False), uuid4()) is False
    assert await available_for_organization(_OrgDb(None), uuid4()) is False
    assert await available_for_organization(_OrgDb(True), uuid4()) is True


async def test_catalog_availability_follows_the_organization():
    from types import SimpleNamespace
    from uuid import uuid4

    from app.services.workflow_registry import WorkflowRegistryService

    ctx = SimpleNamespace(organization_id=uuid4())
    for enabled, expected in ((False, False), (True, True)):
        catalog = await WorkflowRegistryService(_OrgDb(enabled)).node_catalog(ctx)
        nodes = [item for item in catalog.items if item.id.startswith("graph_mailbox.")]
        assert len(nodes) == 3
        assert all(item.available is expected for item in nodes)
    catalog = await WorkflowRegistryService(_OrgDb(True)).node_catalog()
    assert all(not item.available for item in catalog.items if item.id.startswith("graph_mailbox."))


async def test_publish_and_handlers_refuse_while_the_organization_is_off(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import uuid4

    from app.workflows.contracts.results import Failed
    from app.workflows.nodes.graph_mailbox import _handler
    from app.workflows.nodes.graph_mailbox._handler import (
        GraphMailboxConfig,
        PollInput,
        check_resources,
        handle_poll,
    )

    organization_id = uuid4()
    config = GraphMailboxConfig(connection_id=uuid4())

    problems = await check_resources(
        _OrgDb(False), SimpleNamespace(organization_id=organization_id), config
    )
    assert problems and "organization settings" in problems[0][1]

    @asynccontextmanager
    async def worker_db():
        yield _OrgDb(False)

    monkeypatch.setattr(_handler, "get_worker_db_context", worker_db)
    monkeypatch.setattr(
        _handler.context,
        "current",
        lambda: SimpleNamespace(
            auth=SimpleNamespace(organization_id=organization_id, user_id=uuid4()),
            workflow_run_id=uuid4(),
        ),
    )
    result = await handle_poll(config, PollInput())
    assert isinstance(result, Failed)
    assert result.error.code == "GRAPH_MAILBOX_DISABLED"


def test_account_must_be_application_with_mail_read_and_mailbox():
    from types import SimpleNamespace
    from typing import cast

    from app.db.models.mcp_connection import McpConnection
    from app.workflows.nodes.graph_mailbox._handler import _check_account

    good = SimpleNamespace(
        auth_type="application",
        catalog_key="microsoft",
        granted_scopes=["Mail.Read"],
        account_email=MAILBOX,
    )
    assert _check_account(cast(McpConnection, good)) == MAILBOX
    for change in (
        {"auth_type": "oauth"},
        {"catalog_key": "google"},
        {"granted_scopes": ["Mail.ReadWrite"]},
        {"account_email": None},
    ):
        bad = SimpleNamespace(**{**vars(good), **change})
        with pytest.raises(AuthorizationError):
            _check_account(cast(McpConnection, bad))


def test_config_carries_no_credential_fields():
    from app.workflows.nodes.graph_mailbox._handler import GraphMailboxConfig

    fields = set(GraphMailboxConfig.model_fields)
    assert not fields & {"secret", "client_secret", "token", "password", "credential"}
    assert "connection_id" in fields


def _delta_link(folder_id: str = FOLDER_ID, token: str = "next") -> str:
    return (
        f"https://graph.microsoft.com/v1.0/users/{MAILBOX}"
        f"/mailFolders/{folder_id}/messages/delta?$deltatoken={token}"
    )


async def test_error_shapes_unreachable_and_unreadable_responses():
    cases = [
        (401, {"error": {"code": 123}}, "Mail.Read"),
        (403, {"error": "nope"}, "Mail.Read"),
        (404, None, "could not find"),
        (500, ["not", "a", "dict"], "refused this mailbox read"),
    ]
    for status, body, match in cases:

        def handler(request: httpx.Request, status: int = status, body: object = body):
            if body is None:
                return httpx.Response(status, text="not json")
            return httpx.Response(status, json=body)

        with pytest.raises(GraphMailboxError, match=match) as caught:
            await graph_mailbox.read_message(
                TOKEN,
                mailbox=MAILBOX,
                message_id="m1",
                transport=httpx.MockTransport(handler),
            )
        assert caught.value.status == status
        assert "synthetic-token" not in str(caught.value)

    def unreachable(request: httpx.Request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(GraphMailboxError, match="could not be reached") as caught:
        await graph_mailbox.read_message(
            TOKEN, mailbox=MAILBOX, message_id="m1", transport=httpx.MockTransport(unreachable)
        )
    assert caught.value.retryable

    for response in (httpx.Response(200, text="not json"), httpx.Response(200, json=[1])):
        with pytest.raises(GraphMailboxError, match="unreadable"):
            await graph_mailbox.read_message(
                TOKEN,
                mailbox=MAILBOX,
                message_id="m1",
                transport=httpx.MockTransport(lambda request, r=response: r),
            )


async def test_folder_paths_resolve_segment_by_segment():
    seen_filters: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        if path == f"/v1.0/users/{MAILBOX}/mailFolders/inbox":
            return httpx.Response(200, json={"id": FOLDER_ID})
        if path == f"/v1.0/users/{MAILBOX}/mailFolders/{FOLDER_ID}/childFolders":
            seen_filters.append(request.url.params["$filter"])
            return httpx.Response(200, json={"value": [{"id": "invoices-id"}]})
        if path == f"/v1.0/users/{MAILBOX}/mailFolders":
            seen_filters.append(request.url.params["$filter"])
            return httpx.Response(200, json={"value": [{"id": "custom-id"}]})
        if path == f"/v1.0/users/{MAILBOX}/mailFolders/custom-id/childFolders":
            return httpx.Response(200, json={"value": [{"id": "nested-id"}]})
        if path.endswith("/messages/delta"):
            folder_id = path.split("/mailFolders/")[1].split("/")[0]
            return httpx.Response(
                200, json={"value": [], "@odata.deltaLink": _delta_link(folder_id)}
            )
        return httpx.Response(404, json={})

    transport = httpx.MockTransport(handler)
    for folder in ("Inbox/O'Brien", "Custom/Nested", "/"):
        page = await graph_mailbox.poll(
            TOKEN,
            mailbox=MAILBOX,
            scope=MailboxScope(folder=folder, activation_from=ACTIVATION),
            cursor=None,
            max_messages=10,
            transport=transport,
        )
        assert page.messages == []
    assert "O''Brien" in seen_filters[0]

    def missing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/mailFolders/inbox"):
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"value": []})

    for folder in ("inbox", "Nowhere"):
        with pytest.raises(GraphMailboxError, match="could not find this mailbox folder"):
            await graph_mailbox.poll(
                TOKEN,
                mailbox=MAILBOX,
                scope=MailboxScope(folder=folder, activation_from=ACTIVATION),
                cursor=None,
                max_messages=10,
                transport=httpx.MockTransport(missing),
            )


async def test_poll_tolerates_odd_message_shapes_and_enforces_scope_by_id():
    good = message("good", received="2026-12-02T09:00:00")  # naive reads as UTC
    good["toRecipients"] = [
        {"emailAddress": {"name": "", "address": ""}},
        {"emailAddress": {"name": "Named Only", "address": ""}},
        {"emailAddress": {"name": "", "address": "bare@example.com"}},
        "junk",
    ]
    no_recipients = message("bare", received="2026-12-02T10:00:00Z")
    no_recipients["toRecipients"] = "not-a-list"
    no_recipients["from"] = None
    values: list[object] = [
        "junk",
        {"id": "gone", "@removed": {"reason": "deleted"}},
        message("draft", received="2026-12-02T09:00:00Z") | {"isDraft": True},
        {"subject": "no id", "receivedDateTime": "2026-12-02T09:00:00Z"},
        message("bad-date", received="not-a-date"),
        message("no-date", received="2026-12-02T09:00:00Z") | {"receivedDateTime": None},
        good,
        no_recipients,
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/mailFolders/inbox"):
            return httpx.Response(200, json={"id": FOLDER_ID})
        return httpx.Response(200, json={"value": values, "@odata.deltaLink": _delta_link()})

    page = await graph_mailbox.poll(
        TOKEN,
        mailbox=MAILBOX,
        scope=MailboxScope(activation_from=ACTIVATION),
        cursor=None,
        max_messages=50,
        transport=httpx.MockTransport(handler),
    )
    assert [m.message_id for m in page.messages] == ["good", "bare"]
    assert page.messages[0].recipients == ["Named Only", "bare@example.com"]
    assert page.messages[0].received_at is not None
    assert page.messages[0].received_at.tzinfo is not None
    assert page.messages[1].sender_address == "" and page.messages[1].recipients == []

    graph_mailbox.check_scope(MailboxScope(activation_from=ACTIVATION), page.messages[0])
    with pytest.raises(AuthorizationError, match="outside this step"):
        graph_mailbox.check_scope(
            MailboxScope(activation_from=ACTIVATION, sender_contains="nobody.example"),
            page.messages[0],
        )


async def test_poll_pagination_bounds_and_broken_delta_pages():
    # Two pages, with a duplicate across the seam.
    pages = [
        {
            "value": [message("m1", received="2026-12-02T09:00:00Z")],
            "@odata.nextLink": _delta_link(token="page2"),
        },
        {
            "value": [
                message("m1", received="2026-12-02T09:00:00Z"),
                message("m2", received="2026-12-03T09:00:00Z"),
            ],
            "@odata.deltaLink": _delta_link(token="done"),
        },
    ]
    calls = 0

    def paged(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path.endswith("/mailFolders/inbox"):
            return httpx.Response(200, json={"id": FOLDER_ID})
        body = pages[min(calls, 1)]
        calls += 1
        return httpx.Response(200, json=body)

    page = await graph_mailbox.poll(
        TOKEN,
        mailbox=MAILBOX,
        scope=MailboxScope(activation_from=ACTIVATION),
        cursor=None,
        max_messages=50,
        transport=httpx.MockTransport(paged),
    )
    assert [m.message_id for m in page.messages] == ["m1", "m2"] and not page.has_more

    # A delta that never ends stops at the page bound and says has_more.
    delta_calls = 0

    def endless(request: httpx.Request) -> httpx.Response:
        nonlocal delta_calls
        if request.url.path.endswith("/mailFolders/inbox"):
            return httpx.Response(200, json={"id": FOLDER_ID})
        delta_calls += 1
        return httpx.Response(
            200,
            json={
                "value": [message("m1", received="2026-12-02T09:00:00Z")],
                "@odata.nextLink": _delta_link(token=f"page{delta_calls}"),
            },
        )

    page = await graph_mailbox.poll(
        TOKEN,
        mailbox=MAILBOX,
        scope=MailboxScope(),
        cursor=None,
        max_messages=50,
        transport=httpx.MockTransport(endless),
    )
    assert delta_calls == 10 and page.has_more and page.baseline

    for body, match in (
        ({"value": "not-a-list", "@odata.deltaLink": _delta_link()}, "message list"),
        ({"value": []}, "resume cursor"),
    ):

        def broken(request: httpx.Request, body: dict = body) -> httpx.Response:
            if request.url.path.endswith("/mailFolders/inbox"):
                return httpx.Response(200, json={"id": FOLDER_ID})
            return httpx.Response(200, json=body)

        with pytest.raises(GraphMailboxError, match=match):
            await graph_mailbox.poll(
                TOKEN,
                mailbox=MAILBOX,
                scope=MailboxScope(activation_from=ACTIVATION),
                cursor=None,
                max_messages=50,
                transport=httpx.MockTransport(broken),
            )


async def test_second_expired_delta_after_restart_raises():
    double = GraphDouble()
    first = await poll(double, None)
    failures = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal failures
        failures += 1
        return httpx.Response(410, json={"error": {"code": "SyncStateNotFound"}})

    with pytest.raises(GraphMailboxError) as caught:
        await graph_mailbox.poll(
            TOKEN,
            mailbox=MAILBOX,
            scope=MailboxScope(activation_from=ACTIVATION),
            cursor=first.next_cursor,
            max_messages=50,
            transport=httpx.MockTransport(handler),
        )
    assert caught.value.status == 410 and failures == 2


async def test_cursor_pointing_outside_the_folder_is_refused():
    import base64
    import json

    double = GraphDouble()
    first = await poll(double, None)
    raw = first.next_cursor + "=" * (-len(first.next_cursor) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(raw))
    decoded["link"] = "https://evil.example/v1.0/users/other/mailFolders/x/messages/delta"
    forged = base64.urlsafe_b64encode(json.dumps(decoded).encode()).decode().rstrip("=")
    requests = len(double.requests)
    with pytest.raises(BadRequestError, match="outside its mailbox folder"):
        await poll(double, forged)
    assert len(double.requests) == requests
    assert graph_mailbox.cursor_fingerprint(None) is None
    fingerprint = graph_mailbox.cursor_fingerprint(first.next_cursor)
    assert fingerprint and len(fingerprint) == 16 and fingerprint != first.next_cursor


async def test_read_message_odd_shapes():
    def make(body: dict, attachments: object = None):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/attachments"):
                return httpx.Response(200, json={"value": attachments})
            return httpx.Response(200, json=body)

        return httpx.MockTransport(handler)

    base = message("m1", received="2026-12-02T09:00:00Z")
    detail = await graph_mailbox.read_message(
        TOKEN,
        mailbox=MAILBOX,
        message_id="m1",
        transport=make({**base, "hasAttachments": False, "body": "junk", "categories": "junk"}),
    )
    assert detail.body_text == "" and detail.categories == [] and detail.attachments == []

    detail = await graph_mailbox.read_message(
        TOKEN,
        mailbox=MAILBOX,
        message_id="m1",
        transport=make(
            {**base, "categories": ["intake", 7]},
            attachments="not-a-list",
        ),
    )
    assert detail.categories == ["intake"] and detail.attachments == []

    detail = await graph_mailbox.read_message(
        TOKEN,
        mailbox=MAILBOX,
        message_id="m1",
        transport=make(
            base,
            attachments=[
                "junk",
                {"name": "no-id.pdf"},
                {"id": "a9", "name": "ok.pdf", "size": "big"},
            ],
        ),
    )
    assert [a.attachment_id for a in detail.attachments] == ["a9"]
    assert detail.attachments[0].size is None
    assert detail.attachments[0].content_type == "application/octet-stream"

    with pytest.raises(GraphMailboxError, match="no readable message"):
        await graph_mailbox.read_message(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            transport=make({**base, "isDraft": True}),
        )


async def test_fetch_attachment_failure_shapes():
    def make(metadata: dict, value: object):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/$value"):
                if isinstance(value, Exception):
                    raise value
                return value  # type: ignore[return-value]
            return httpx.Response(200, json=metadata)

        return httpx.MockTransport(handler)

    meta = {
        "@odata.type": "#microsoft.graph.fileAttachment",
        "id": "a1",
        "name": "invoice.pdf",
        "contentType": "application/pdf",
        "size": 5,
        "isInline": False,
    }
    with pytest.raises(GraphMailboxError, match="no file bytes"):
        await graph_mailbox.fetch_attachment(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            attachment_id="a1",
            max_bytes=100,
            transport=make(
                {**meta, "@odata.type": "#microsoft.graph.itemAttachment"},
                httpx.Response(200, content=b"12345"),
            ),
        )
    with pytest.raises(GraphMailboxError) as caught:
        await graph_mailbox.fetch_attachment(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            attachment_id="a1",
            max_bytes=100,
            transport=make(meta, httpx.Response(500, json={"error": {"code": "boom"}})),
        )
    assert caught.value.status == 500 and caught.value.retryable
    with pytest.raises(GraphMailboxError, match="could not be reached"):
        await graph_mailbox.fetch_attachment(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            attachment_id="a1",
            max_bytes=100,
            transport=make(
                meta,
                httpx.ConnectError(
                    "down", request=httpx.Request("GET", "https://graph.microsoft.com/x")
                ),
            ),
        )
    with pytest.raises(GraphMailboxError, match="different number of attachment bytes"):
        await graph_mailbox.fetch_attachment(
            TOKEN,
            mailbox=MAILBOX,
            message_id="m1",
            attachment_id="a1",
            max_bytes=100,
            transport=make({**meta, "size": 2}, httpx.Response(200, content=b"12345")),
        )


def _good_account():
    from types import SimpleNamespace
    from uuid import uuid4

    return SimpleNamespace(
        id=uuid4(),
        auth_type="application",
        catalog_key="microsoft",
        granted_scopes=["Mail.Read"],
        account_email=MAILBOX,
    )


async def test_handler_scope_and_not_configured_refusals():
    from uuid import uuid4

    from app.workflows.contracts.results import Failed
    from app.workflows.nodes.graph_mailbox._handler import (
        FetchAttachmentInput,
        GraphMailboxConfig,
        PollInput,
        ReadMessageInput,
        handle_fetch,
        handle_poll,
        handle_read,
    )

    config = GraphMailboxConfig(connection_id=uuid4(), folder="Inbox/Invoices")
    assert config.scope.folder == "Inbox/Invoices"
    for result in (
        await handle_poll(None, PollInput()),
        await handle_poll(config, None),
        await handle_read(None, ReadMessageInput(message_id="m1")),
        await handle_fetch(config, None),
        await handle_fetch(None, FetchAttachmentInput(message_id="m1", attachment_id="a1")),
    ):
        assert isinstance(result, Failed)
        assert result.error.code == "GRAPH_MAILBOX_NOT_CONFIGURED"


async def test_check_resources_when_the_organization_is_on(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from app.workflows.nodes.graph_mailbox import _handler
    from app.workflows.nodes.graph_mailbox._handler import (
        GraphMailboxConfig,
        PollInput,
        check_resources,
    )

    organization_id = uuid4()
    auth = SimpleNamespace(organization_id=organization_id)
    config = GraphMailboxConfig(connection_id=uuid4())

    problems = await check_resources(_OrgDb(True), auth, PollInput())
    assert problems == [("connection_id", "Choose a mailbox account")]

    def service_returning(accounts: list):
        class Service:
            def __init__(self, db: object) -> None:
                pass

            async def binding_accounts(self, product: object, selection: object, auth: object):
                return accounts

        return Service

    monkeypatch.setattr(_handler, "IntegrationService", service_returning([_good_account()]))
    assert await check_resources(_OrgDb(True), auth, config) == []

    bad = _good_account()
    bad.granted_scopes = ["Mail.ReadWrite"]
    monkeypatch.setattr(_handler, "IntegrationService", service_returning([bad]))
    problems = await check_resources(_OrgDb(True), auth, config)
    assert problems and problems[0][0] == "connection_id" and "Mail.Read" in problems[0][1]

    class Refusing:
        def __init__(self, db: object) -> None:
            pass

        async def binding_accounts(self, product: object, selection: object, auth: object):
            raise AuthorizationError(message="not your account")

    monkeypatch.setattr(_handler, "IntegrationService", Refusing)
    problems = await check_resources(_OrgDb(True), auth, config)
    assert problems == [("connection_id", "not your account")]


async def test_resolve_checks_author_and_mints_a_token(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import uuid4

    from app.services.integrations import authority
    from app.workflows.nodes.graph_mailbox import _handler
    from app.workflows.nodes.graph_mailbox._handler import GraphMailboxConfig, _resolve

    organization_id, user_id, run_id = uuid4(), uuid4(), uuid4()
    account = _good_account()
    seen: dict = {}

    @asynccontextmanager
    async def worker_db():
        yield _OrgDb(True)

    class Service:
        def __init__(self, db: object) -> None:
            pass

        async def account(self, product: object, selection: object, **kwargs: object):
            seen["account_kwargs"] = kwargs
            return account

    class Connections:
        token: object = SecretStr("synthetic-token")

        def __init__(self, db: object) -> None:
            pass

        async def integration_access_token(self, acct: object, *, organization_id: object):
            return type(self).token

    async def run_author(db: object, **kwargs: object):
        seen["author_kwargs"] = kwargs
        return "author-ctx"

    async def authorize(db: object, acct: object, author: object) -> None:
        seen["authorized"] = (acct, author)

    monkeypatch.setattr(_handler, "get_worker_db_context", worker_db)
    monkeypatch.setattr(_handler, "IntegrationService", Service)
    monkeypatch.setattr(_handler, "McpConnectionService", Connections)
    monkeypatch.setattr(authority, "run_author", run_author)
    monkeypatch.setattr(authority, "authorize", authorize)
    monkeypatch.setattr(
        _handler.context,
        "current",
        lambda: SimpleNamespace(
            auth=SimpleNamespace(organization_id=organization_id, user_id=user_id),
            workflow_run_id=run_id,
        ),
    )
    config = GraphMailboxConfig(connection_id=account.id)
    resolved_account, mailbox, token = await _resolve(config)
    assert resolved_account is account and mailbox == MAILBOX
    assert token.get_secret_value() == "synthetic-token"
    assert seen["authorized"] == (account, "author-ctx")
    assert seen["author_kwargs"]["workflow_run_id"] == run_id
    assert seen["account_kwargs"]["person_id"] is None

    Connections.token = None
    with pytest.raises(AuthorizationError, match="connected again"):
        await _resolve(config)


async def test_handlers_poll_read_fetch_outcomes(monkeypatch):
    from datetime import UTC as _UTC
    from datetime import datetime as _datetime
    from uuid import uuid4

    from app.services.integrations.graph_mailbox import (
        FetchedAttachment,
        MessageDetail,
        PollPage,
    )
    from app.services.workflow_execution.exceptions import WorkflowFileQuotaError
    from app.workflows.contracts.io import FileRef
    from app.workflows.contracts.results import Completed, Failed
    from app.workflows.nodes.graph_mailbox import _handler
    from app.workflows.nodes.graph_mailbox._handler import (
        FetchAttachmentInput,
        GraphMailboxConfig,
        PollInput,
        ReadMessageInput,
        handle_fetch,
        handle_poll,
        handle_read,
    )

    account = _good_account()
    config = GraphMailboxConfig(connection_id=account.id)

    async def resolve(cfg: object):
        return account, MAILBOX, TOKEN

    monkeypatch.setattr(_handler, "_resolve", resolve)

    async def fake_poll(token: object, **kwargs: object) -> PollPage:
        assert kwargs["mailbox"] == MAILBOX and kwargs["max_messages"] == 5
        return PollPage(messages=[], next_cursor="cursor-1", baseline=False, has_more=True)

    monkeypatch.setattr(_handler.mailbox_service, "poll", fake_poll)
    result = await handle_poll(config, PollInput(max_messages=5))
    assert isinstance(result, Completed)
    assert result.output.next_cursor == "cursor-1" and result.output.mailbox == MAILBOX

    async def throttled(token: object, **kwargs: object) -> PollPage:
        raise GraphMailboxError("slow down", status=429, retry_after="30")

    monkeypatch.setattr(_handler.mailbox_service, "poll", throttled)
    result = await handle_poll(config, PollInput())
    assert isinstance(result, Failed)
    assert result.error.code == "GRAPH_MAILBOX_ERROR" and result.error.retryable
    assert result.error.details == {"status": 429, "retry_after": "30"}

    async def refused(cfg: object):
        raise AuthorizationError(message="not allowed")

    monkeypatch.setattr(_handler, "_resolve", refused)
    result = await handle_poll(config, PollInput())
    assert isinstance(result, Failed) and result.error.message == "not allowed"
    monkeypatch.setattr(_handler, "_resolve", resolve)

    detail = MessageDetail(
        message_id="m1",
        dedupe_key=f"graph:{MAILBOX}:m1",
        internet_message_id="",
        conversation_id="",
        subject="Invoice",
        sender_name="Vendor",
        sender_address="ap@vendor.example",
        recipients=[],
        received_at=_datetime(2026, 12, 2, tzinfo=_UTC),
        has_attachments=True,
        body_preview="",
        body_text="body",
        importance="normal",
        categories=[],
        attachments=[],
    )
    scoped: list[object] = []

    async def fake_read(token: object, **kwargs: object) -> MessageDetail:
        return detail

    monkeypatch.setattr(_handler.mailbox_service, "read_message", fake_read)
    monkeypatch.setattr(
        _handler.mailbox_service, "check_scope", lambda scope, msg: scoped.append(msg)
    )
    result = await handle_read(config, ReadMessageInput(message_id="m1"))
    assert isinstance(result, Completed) and result.output.message_id == "m1"
    assert scoped == [detail]

    async def failing_read(token: object, **kwargs: object) -> MessageDetail:
        raise GraphMailboxError("gone", status=404)

    monkeypatch.setattr(_handler.mailbox_service, "read_message", failing_read)
    result = await handle_read(config, ReadMessageInput(message_id="m1"))
    assert isinstance(result, Failed) and result.error.details == {"status": 404}
    monkeypatch.setattr(_handler.mailbox_service, "read_message", fake_read)

    async def fake_fetch(token: object, **kwargs: object) -> FetchedAttachment:
        return FetchedAttachment(name="", content_type="application/pdf", size=4, data=b"%PDF")

    saved: dict = {}

    async def fake_save(data: bytes, *, content_type: str, filename: str | None) -> FileRef:
        saved.update(data=data, content_type=content_type, filename=filename)
        return FileRef(file_id=uuid4(), content_type=content_type, byte_size=len(data))

    monkeypatch.setattr(_handler.mailbox_service, "fetch_attachment", fake_fetch)
    monkeypatch.setattr(_handler.files, "save", fake_save)
    scoped.clear()
    result = await handle_fetch(config, FetchAttachmentInput(message_id="m1", attachment_id="a1"))
    assert isinstance(result, Completed)
    assert result.output.byte_size == 4 and result.output.filename == ""
    assert saved["filename"] is None and scoped == []  # no scope filters, no pre-read

    filtered = GraphMailboxConfig(connection_id=account.id, sender_contains="vendor.example")
    result = await handle_fetch(filtered, FetchAttachmentInput(message_id="m1", attachment_id="a1"))
    assert isinstance(result, Completed) and scoped == [detail]

    async def quota_save(data: bytes, *, content_type: str, filename: str | None) -> FileRef:
        raise WorkflowFileQuotaError(scope="run", limit=1, stored=1, requested=len(data))

    monkeypatch.setattr(_handler.files, "save", quota_save)
    result = await handle_fetch(config, FetchAttachmentInput(message_id="m1", attachment_id="a1"))
    assert isinstance(result, Failed) and result.error.code == "FILE_QUOTA_EXCEEDED"

    async def failing_fetch(token: object, **kwargs: object) -> FetchedAttachment:
        raise GraphMailboxError("gone", status=404)

    monkeypatch.setattr(_handler.mailbox_service, "fetch_attachment", failing_fetch)
    result = await handle_fetch(config, FetchAttachmentInput(message_id="m1", attachment_id="a1"))
    assert isinstance(result, Failed) and result.error.details == {"status": 404}
