"""Business Central native integration."""

from typing import ClassVar

from pydantic import ConfigDict

from app.agents.capabilities._registry import CapabilityBuildContext, CapabilityToolInfo, register
from app.agents.capabilities.business_central._capability import NativeIntegration
from app.agents.capabilities.business_central._toolset import build_toolset
from app.services.integrations import PRODUCTS, AccountSelection

_PRODUCT = PRODUCTS["business_central"]


class ProductConfig(AccountSelection):
    model_config = ConfigDict(json_schema_extra={"x-integration-provider": _PRODUCT.provider})
    _product_id: ClassVar[str | None] = "business_central"


@register(
    id=_PRODUCT.id,
    name=_PRODUCT.name,
    category="integrations",
    description="Read Business Central reference data and create unposted purchase-invoice drafts "
    "through the organization account pinned to one company. Drafts are never posted, "
    "approved or deleted; creation requires approval and drafting enabled on the connection.",
    config_schema=ProductConfig,
    tools=tuple(
        CapabilityToolInfo(
            id=f"{_PRODUCT.id}_{operation.id}",
            description=operation.description,
            side_effecting=operation.side_effecting,
            read_only=not operation.side_effecting,
            always_requires_approval=operation.side_effecting,
        )
        for operation in _PRODUCT.operations
    ),
)
def _build(ctx: CapabilityBuildContext) -> NativeIntegration:
    config = ProductConfig.model_validate(ctx.config)
    return NativeIntegration(
        product_id=_PRODUCT.id, selection=config, toolset=build_toolset(_PRODUCT.id, config)
    )
