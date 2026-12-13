"""`graph_mailbox.*`: read-only Microsoft Graph mailbox polling (#469).

Three nodes over one organization application account: poll a folder by
delta cursor, read one message, fetch one attachment as a run file. The
account must be an Entra application account bound to this organization with
the ``Mail.Read`` application permission and a target mailbox; a delegated
or personal account, and a broader role without ``Mail.Read``, are refused.
No node here can modify the mailbox - the service allowlists three reads.

The poll cursor is the workflow's to persist, after it has registered the
messages the poll returned. A failed poll returns no cursor, so the stored
position never advances past unregistered mail.

Enablement is the organization's own parameter (`graph_mailbox_enabled`, off
by default, switched in organization settings), not a deployment flag: an
organization that has not opted in gets no palette entries, no publish and no
execution, and opting in changes nothing for any other organization.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, AuthorizationError
from app.core.permissions import AuthContext
from app.db.models.mcp_connection import McpConnection
from app.db.session import get_worker_db_context
from app.repositories import organization as organization_repo
from app.services.integrations import PRODUCTS, AccountSelection, IntegrationService
from app.services.integrations import graph_mailbox as mailbox_service
from app.services.integrations.graph_mailbox import (
    AttachmentSummary,
    GraphMailboxError,
    MailboxScope,
    MessageDetail,
    MessageSummary,
)
from app.services.mcp_connection import McpConnectionService
from app.services.workflow_execution import context
from app.services.workflow_execution.exceptions import WorkflowFileQuotaError
from app.workflows import files
from app.workflows.contracts.io import FileRef
from app.workflows.contracts.results import Completed, Failed, NodeResult, WorkflowError

MAX_ATTACHMENT_BYTES = 104_857_600


class GraphMailboxConfig(BaseModel):
    """The organization mailbox account and the scope every read stays inside."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    connection_id: UUID = Field(
        title="Mailbox account",
        description=(
            "An organization Microsoft application account with Mail.Read and a "
            "target mailbox. The credential stays in the vault."
        ),
        json_schema_extra={"x-resource": "connected_account"},
    )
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
            "Only mail received at or after this moment is read. Leave empty to "
            "baseline at the first poll and read only mail that arrives after it."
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

    @property
    def scope(self) -> MailboxScope:
        return MailboxScope(
            folder=self.folder,
            activation_from=self.activation_from,
            sender_contains=self.sender_contains,
            subject_contains=self.subject_contains,
        )


class PollInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cursor: str | None = Field(
        default=None,
        max_length=262_144,
        title="Cursor",
        description=(
            "The next_cursor a previous poll returned, persisted after its messages "
            "were registered. Empty baselines, or replays from the activation time."
        ),
    )
    max_messages: int = Field(default=50, ge=1, le=200, title="Most messages")


class PollOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    messages: list[MessageSummary]
    next_cursor: str
    baseline: bool
    has_more: bool
    mailbox: str


class ReadMessageInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str = Field(min_length=1, max_length=2000, title="Message ID")


class FetchAttachmentInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str = Field(min_length=1, max_length=2000, title="Message ID")
    attachment_id: str = Field(min_length=1, max_length=2000, title="Attachment ID")
    max_bytes: int = Field(
        default=25_000_000,
        ge=1,
        le=MAX_ATTACHMENT_BYTES,
        title="Largest attachment (bytes)",
        description="Refuse an attachment larger than this; never truncate it.",
    )


class FetchAttachmentOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    file: FileRef
    attachment: AttachmentSummary
    filename: str
    content_type: str
    byte_size: int


DISABLED_MESSAGE = (
    "Microsoft Graph mailbox polling is off for this organization; "
    "an Owner or Admin can turn it on in organization settings"
)


class GraphMailboxDisabledError(AuthorizationError):
    """This organization has not opted in to mailbox polling (#469)."""

    code = "GRAPH_MAILBOX_DISABLED"

    def __init__(self) -> None:
        super().__init__(message=DISABLED_MESSAGE)


async def available_for_organization(db: AsyncSession, organization_id: UUID) -> bool:
    """Whether this organization has switched mailbox polling on."""
    org = await organization_repo.get_by_id(db, organization_id)
    return org is not None and org.graph_mailbox_enabled


def _check_account(account: McpConnection) -> str:
    """The target mailbox, or a refusal naming what the account must be."""
    if account.auth_type != "application" or account.catalog_key != "microsoft":
        raise AuthorizationError(
            message="Choose an organization Microsoft application account for mailbox polling"
        )
    if mailbox_service.REQUIRED_ROLE not in (account.granted_scopes or ()):
        raise AuthorizationError(
            message=(
                "This account does not hold the Mail.Read application permission; "
                "grant it in Entra, consent it, and reconnect the account read-only"
            )
        )
    if not account.account_email:
        raise AuthorizationError(message="This application account has no target mailbox")
    return account.account_email


async def check_resources(
    db: AsyncSession, auth: AuthContext, config: BaseModel
) -> list[tuple[str, str]]:
    """Refuse a graph whose author cannot bind a qualifying mailbox account."""
    if not await available_for_organization(db, auth.organization_id):
        return [("", DISABLED_MESSAGE)]
    if not isinstance(config, GraphMailboxConfig):
        return [("connection_id", "Choose a mailbox account")]
    try:
        accounts = await IntegrationService(db).binding_accounts(
            PRODUCTS["outlook_mail"],
            AccountSelection(account="organization", connection_id=config.connection_id),
            auth,
        )
        for account in accounts:
            _check_account(account)
    except AppException as exc:
        return [("connection_id", exc.message)]
    return []


async def _resolve(
    config: GraphMailboxConfig,
) -> tuple[McpConnection, str, SecretStr]:
    """The account, its mailbox and a fresh token, checked for this run's org.

    Cross-org isolation is the account lookup itself: the connection must be
    an organization account of the run's organization, and the binding
    author's current access is rechecked before the vault credential is spent.
    """
    current = context.current()
    async with get_worker_db_context() as db:
        if not await available_for_organization(db, current.auth.organization_id):
            raise GraphMailboxDisabledError()
        service = IntegrationService(db)
        account = await service.account(
            PRODUCTS["outlook_mail"],
            AccountSelection(account="organization", connection_id=config.connection_id),
            organization_id=current.auth.organization_id,
            person_id=None,
        )
        mailbox = _check_account(account)
        from app.services.integrations.authority import authorize, run_author

        author = await run_author(
            db,
            organization_id=current.auth.organization_id,
            person_id=current.auth.user_id,
            agent_run_id=None,
            workflow_run_id=current.workflow_run_id,
        )
        await authorize(db, account, author)
        token = await McpConnectionService(db).integration_access_token(
            account, organization_id=current.auth.organization_id
        )
    if token is None:
        raise AuthorizationError(
            message="This mailbox account needs to be connected again before polling"
        )
    return account, mailbox, token


def _failed(exc: AppException) -> Failed:
    if isinstance(exc, GraphMailboxError):
        return Failed(
            error=WorkflowError(
                code=exc.code,
                message=exc.message,
                details=dict(exc.details or {}),
                retryable=exc.retryable,
            )
        )
    return Failed(error=WorkflowError(code=exc.code, message=exc.message, bypassable=False))


async def handle_poll(config: BaseModel | None, node_input: BaseModel | None) -> NodeResult:
    if not isinstance(config, GraphMailboxConfig) or not isinstance(node_input, PollInput):
        return files.failed("GRAPH_MAILBOX_NOT_CONFIGURED", "Choose a mailbox account to poll")
    try:
        account, mailbox, token = await _resolve(config)
        page = await mailbox_service.poll(
            token,
            mailbox=mailbox,
            scope=config.scope,
            cursor=node_input.cursor,
            max_messages=node_input.max_messages,
            connection_id=str(account.id),
        )
    except AppException as exc:
        return _failed(exc)
    return Completed(
        output=PollOutput(
            messages=page.messages,
            next_cursor=page.next_cursor,
            baseline=page.baseline,
            has_more=page.has_more,
            mailbox=mailbox,
        )
    )


async def handle_read(config: BaseModel | None, node_input: BaseModel | None) -> NodeResult:
    if not isinstance(config, GraphMailboxConfig) or not isinstance(node_input, ReadMessageInput):
        return files.failed("GRAPH_MAILBOX_NOT_CONFIGURED", "Choose a mailbox account and message")
    try:
        account, mailbox, token = await _resolve(config)
        detail = await mailbox_service.read_message(
            token,
            mailbox=mailbox,
            message_id=node_input.message_id,
            connection_id=str(account.id),
        )
        mailbox_service.check_scope(config.scope, detail)
    except AppException as exc:
        return _failed(exc)
    return Completed(output=detail)


async def handle_fetch(config: BaseModel | None, node_input: BaseModel | None) -> NodeResult:
    if not isinstance(config, GraphMailboxConfig) or not isinstance(
        node_input, FetchAttachmentInput
    ):
        return files.failed(
            "GRAPH_MAILBOX_NOT_CONFIGURED", "Choose a mailbox account, message and attachment"
        )
    try:
        account, mailbox, token = await _resolve(config)
        if config.activation_from or config.sender_contains or config.subject_contains:
            detail = await mailbox_service.read_message(
                token,
                mailbox=mailbox,
                message_id=node_input.message_id,
                connection_id=str(account.id),
            )
            mailbox_service.check_scope(config.scope, detail)
        fetched = await mailbox_service.fetch_attachment(
            token,
            mailbox=mailbox,
            message_id=node_input.message_id,
            attachment_id=node_input.attachment_id,
            max_bytes=node_input.max_bytes,
            connection_id=str(account.id),
        )
    except AppException as exc:
        return _failed(exc)
    try:
        stored = await files.save(
            fetched.data,
            content_type=files.sniff(fetched.data),
            filename=fetched.name or None,
        )
    except WorkflowFileQuotaError:
        return files.failed(
            "FILE_QUOTA_EXCEEDED", "This run or organization has no room for the attachment"
        )
    return Completed(
        output=FetchAttachmentOutput(
            file=stored,
            attachment=AttachmentSummary(
                attachment_id=node_input.attachment_id,
                dedupe_key=(
                    f"graph:{mailbox.casefold()}:{node_input.message_id}:{node_input.attachment_id}"
                ),
                name=fetched.name,
                content_type=fetched.content_type,
                size=fetched.size,
                is_inline=False,
            ),
            filename=fetched.name,
            content_type=fetched.content_type,
            byte_size=fetched.size,
        )
    )


__all__ = [
    "FetchAttachmentInput",
    "FetchAttachmentOutput",
    "GraphMailboxConfig",
    "MessageDetail",
    "PollInput",
    "PollOutput",
    "ReadMessageInput",
    "available_for_organization",
    "check_resources",
    "handle_fetch",
    "handle_poll",
    "handle_read",
]
