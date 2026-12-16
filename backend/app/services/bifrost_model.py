"""Deployment-managed Bifrost model, provisioned into every organization (#509).

One gateway key and model for the whole deployment, instead of a LiteLLM
proxy profile and a copied key per organization. The key lives only in the
deployment secret store (`BIFROST_API_KEY`); each organization gets a managed
model profile row so agents can select it like any other model, but the row
carries no secret and no endpoint, and organization users cannot edit or
delete it - there is nothing on it to repoint at another host, so the
deployment key cannot be exfiltrated through a profile edit. An organization
may opt out (`organizations.bifrost_model_enabled`); the profile is then
hidden and runs on it are refused.

Provisioning is a reconcile, run at startup and on organization creation:
with no key or no model configured it does nothing, so a deployment that
never sets them never shows a broken model.
"""

import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models.credential import ModelProfile
from app.db.models.organization import Organization

logger = logging.getLogger(__name__)

MANAGED_MARKER = "bifrost"
LABEL = "Bifrost"


def configured() -> bool:
    return bool(
        settings.BIFROST_API_KEY
        and settings.BIFROST_API_KEY.get_secret_value()
        and settings.BIFROST_MODEL
    )


def is_managed(profile: ModelProfile) -> bool:
    return (
        profile.provider == "bifrost"
        and isinstance(profile.params, dict)
        and profile.params.get("deployment_managed") == MANAGED_MARKER
    )


def has_managed_shape(profile: ModelProfile) -> bool:
    """Only the deployment-owned profile shape can use the shared credential."""
    return (
        is_managed(profile)
        and profile.params == {"deployment_managed": MANAGED_MARKER}
        and profile.secret_id is None
        and profile.personal_owner_user_id is None
        and profile.base_url is None
        and profile.runs_without_key is False
        and profile.api == "chat"
        and profile.region is None
        and not profile.fallback_profile_ids
        and profile.custom_pricing is None
    )


async def _ensure_for_org(db: AsyncSession, organization_id: UUID) -> bool:
    profiles = (
        await db.scalars(
            select(ModelProfile).where(ModelProfile.organization_id == organization_id)
        )
    ).all()
    managed = next((p for p in profiles if has_managed_shape(p)), None)
    model = settings.BIFROST_MODEL or ""
    if managed is not None:
        changed = managed.model != model
        managed.model = model
        return changed
    labels = {p.label for p in profiles}
    label = LABEL if LABEL not in labels else f"{LABEL} (deployment)"
    suffix = 2
    while label in labels:
        label = f"{LABEL} (deployment {suffix})"
        suffix += 1
    db.add(
        ModelProfile(
            organization_id=organization_id,
            label=label,
            provider="bifrost",
            model=model,
            secret_id=None,
            runs_without_key=False,
            base_url=None,
            api="chat",
            params={"deployment_managed": MANAGED_MARKER},
            fallback_profile_ids=[],
        )
    )
    return True


async def ensure_bifrost_profiles(db: AsyncSession, organization_id: UUID | None = None) -> int:
    """Provision the managed Bifrost profile into one or every organization."""
    if not configured():
        return 0
    if organization_id is not None:
        org_ids = [organization_id]
    else:
        org_ids = list((await db.scalars(select(Organization.id))).all())
    changed = 0
    for org_id in org_ids:
        if await _ensure_for_org(db, org_id):
            changed += 1
    if changed:
        await db.commit()
        logger.info("Bifrost managed model provisioned/updated in %d organizations", changed)
    return changed
