"""`graph_mailbox.*` - registration and nothing else. See `_handler.py` and `README.md`."""

from app.services.integrations.graph_mailbox import MessageDetail
from app.workflows._registry import register
from app.workflows.contracts.definition import NodeDefinition, Port
from app.workflows.nodes.graph_mailbox._handler import (
    FetchAttachmentInput,
    FetchAttachmentOutput,
    GraphMailboxConfig,
    PollInput,
    PollOutput,
    ReadMessageInput,
    available_for_organization,
    check_resources,
    handle_fetch,
    handle_poll,
    handle_read,
)

__all__ = [
    "FetchAttachmentInput",
    "FetchAttachmentOutput",
    "GraphMailboxConfig",
    "PollInput",
    "PollOutput",
    "ReadMessageInput",
]

register(
    NodeDefinition(
        id="graph_mailbox.poll",
        version=1,
        name="Poll a Microsoft mailbox",
        category="outlook",
        description=(
            "Read new messages from an organization Microsoft application mailbox "
            "since a delta cursor. Read-only; persist next_cursor only after "
            "registering the messages."
        ),
        kind="action",
        config_schema=GraphMailboxConfig,
        input_schema=PollInput,
        output_schema=PollOutput,
        ports=(
            Port(id="in", label="In", kind="input", schema=PollInput),
            Port(id="out", label="Out", kind="output", schema=PollOutput),
        ),
        effect_kind="read",
        retry_guarantee="idempotent",
        handler=handle_poll,
        resource_check=check_resources,
        available_for_organization=available_for_organization,
    )
)

register(
    NodeDefinition(
        id="graph_mailbox.read_message",
        version=1,
        name="Read a Microsoft mailbox message",
        category="outlook",
        description=(
            "Read one message's metadata, text body and attachment list from an "
            "organization Microsoft application mailbox. Read-only."
        ),
        kind="action",
        config_schema=GraphMailboxConfig,
        input_schema=ReadMessageInput,
        output_schema=MessageDetail,
        ports=(
            Port(id="in", label="In", kind="input", schema=ReadMessageInput),
            Port(id="out", label="Out", kind="output", schema=MessageDetail),
        ),
        effect_kind="read",
        retry_guarantee="idempotent",
        handler=handle_read,
        resource_check=check_resources,
        available_for_organization=available_for_organization,
    )
)

register(
    NodeDefinition(
        id="graph_mailbox.fetch_attachment",
        version=1,
        name="Fetch a Microsoft mailbox attachment",
        category="outlook",
        description=(
            "Fetch one file attachment's exact bytes into the run for scanning or "
            "parsing. Oversized attachments fail; nothing is truncated."
        ),
        kind="action",
        config_schema=GraphMailboxConfig,
        input_schema=FetchAttachmentInput,
        output_schema=FetchAttachmentOutput,
        ports=(
            Port(id="in", label="In", kind="input", schema=FetchAttachmentInput),
            Port(id="out", label="Out", kind="output", schema=FetchAttachmentOutput),
        ),
        effect_kind="write",
        retry_guarantee="at_least_once",
        handler=handle_fetch,
        resource_check=check_resources,
        available_for_organization=available_for_organization,
    )
)
