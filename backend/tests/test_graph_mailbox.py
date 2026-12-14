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
