"""`trigger.webhook`: a workflow a signed HTTP delivery starts.

Publishing with `source_id` subscribes this entry to a reusable event source.
Without it, the workflow keeps its own address and signing secret. Both modes
hand the authenticated event on unchanged, as `body` and `delivery_id`.
"""

from pydantic import BaseModel

from app.workflows.contracts.definition import Port
from app.workflows.contracts.payload_schema import typed_trigger_output
from app.workflows.contracts.results import Completed, Failed, NodeResult
from app.workflows.nodes._triggers import WebhookTriggerConfig, WebhookTriggerOutput, run_input_as


def ports_for(config: BaseModel | None) -> tuple[Port, ...]:
    """`out`, carrying a `body` typed by the declared fields when there are any."""
    typed = (
        typed_trigger_output(config, WebhookTriggerOutput, "body")
        if isinstance(config, WebhookTriggerConfig)
        else None
    )
    schema = typed if typed is not None else WebhookTriggerOutput
    return (Port(id="out", label="Out", kind="output", schema=schema),)


async def handle(config: BaseModel | None, node_input: BaseModel | None) -> NodeResult:
    """Hand on the delivery the run was started with."""
    delivery = run_input_as(WebhookTriggerOutput)
    if isinstance(delivery, Failed):
        return delivery
    return Completed[WebhookTriggerOutput](output=delivery)
