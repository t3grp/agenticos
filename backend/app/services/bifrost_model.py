"""Deployment-managed Bifrost model, provisioned into every organization (#509).

One gateway model for the whole deployment, instead of a LiteLLM proxy profile
per organization. Each organization gets a managed model profile row so agents
can select it like any other model, but the row carries no endpoint and
organization users cannot edit or delete it - there is nothing on it to
repoint at another host, so a key cannot be exfiltrated through a profile
edit. An organization may opt out (`organizations.bifrost_model_enabled`); the
profile is then hidden and runs on it are refused.

The key is the organization's own when it has set one (#550): a vault secret
with purpose ``bifrost``, organization visibility, bound as the managed
profile's ``secret_id`` and managed only through the organization settings
card. Without one, runs fall back to the deployment key
(`BIFROST_API_KEY`), which lives only in the deployment secret store and is
never returned to a browser. Either way the endpoint is the deployment's
fixed `BIFROST_BASE_URL`.

Provisioning is a reconcile, run at startup and on organization creation: it
needs only `BIFROST_MODEL`, so an organization can set its own key on a
deployment that carries no key of its own. With no model configured it does
nothing, so a deployment that never sets one never shows a broken model.
"""

import logging
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.config import settings
from app.core.exceptions import (
    AlreadyExistsError,
    AuthorizationError,
    ConfigurationError,
)
from app.core.permissions import AuthContext, Perm
from app.core.secret_kinds import ApiKeySecret, SecretKind
from app.db.models.credential import ModelProfile
from app.db.models.organization import Organization
from app.db.models.organization_secret import OrganizationSecret
from app.db.models.resource_grant import Visibility

logger = logging.getLogger(__name__)

MANAGED_MARKER = "bifrost"
LABEL = "Bifrost"
PURPOSE = "bifrost"
SECRET_NAME = "Bifrost (organization)"

KeySource = Literal["organization", "deployment", "none"]
"""Whose key the managed profile runs on, as settings and listings report it."""


@dataclass(frozen=True)
class BifrostKeyStatus:
    """The key source for one organization, and the rows behind it.

    `secret` is set only for a valid organization key; `hint` is that key's
    last characters, the most a browser ever learns of it. The deployment
    key contributes no hint - it is not the organization's to identify.
    """

    source: KeySource
    hint: str | None = None
    profile: ModelProfile | None = None
    secret: OrganizationSecret | None = None


def deployment_key() -> str | None:
    """The deployment fallback key, or None when the deployment carries none."""
    if settings.BIFROST_API_KEY and settings.BIFROST_API_KEY.get_secret_value():
        return settings.BIFROST_API_KEY.get_secret_value()
    return None


def deployment_configured() -> bool:
    """Whether the deployment alone can run the managed model: key and model."""
    return deployment_key() is not None and bool(settings.BIFROST_MODEL)


def configured() -> bool:
    """The deployment-configured check under its original name (#509)."""
    return deployment_configured()


def is_managed(profile: ModelProfile) -> bool:
    return (
        profile.provider == "bifrost"
        and isinstance(profile.params, dict)
        and profile.params.get("deployment_managed") == MANAGED_MARKER
    )


def valid_org_secret(secret: OrganizationSecret | None, organization_id: UUID) -> bool:
    """Whether a vault row may be spent as this organization's Bifrost key.

    The binding is a plain `secret_id`, so what makes it *the* organization
    key is checked wherever it is read: this organization, the `bifrost`
    purpose, an API-key shape, organization visibility and use. Anything
    else - a row edited underneath the schema, a colleague's private key -
    is not unsealed for the gateway.
    """
    return (
        secret is not None
        and secret.organization_id == organization_id
        and secret.purpose == PURPOSE
        and secret.kind == SecretKind.API_KEY.value
        and secret.visibility == Visibility.ORG.value
        and secret.usage_scope == "organization"
    )


def profile_keyed(profile: ModelProfile) -> bool:
    """Whether the managed profile has a key to run on, from either source.

    The synchronous half of the answer, for listings and publish checks that
    hold the profile row only: a bound secret counts until resolution
    validates it, and the deployment key counts as the fallback. No model
    configured means nothing runs, whatever keys exist.
    """
    return bool(settings.BIFROST_MODEL) and (
        profile.secret_id is not None or deployment_key() is not None
    )


async def managed_profile(db: AsyncSession, organization_id: UUID) -> ModelProfile | None:
    profiles = (
        await db.scalars(
            select(ModelProfile).where(
                ModelProfile.organization_id == organization_id,
                ModelProfile.provider == "bifrost",
            )
        )
    ).all()
    return next((p for p in profiles if is_managed(p)), None)


async def _secret_by_id(
    db: AsyncSession, secret_id: UUID, organization_id: UUID
) -> OrganizationSecret | None:
    return (
        await db.scalars(
            select(OrganizationSecret).where(
                OrganizationSecret.id == secret_id,
                OrganizationSecret.organization_id == organization_id,
            )
        )
    ).one_or_none()


async def key_status(db: AsyncSession, organization_id: UUID) -> BifrostKeyStatus:
    """Whose key this organization runs on: its own, the deployment's, or none."""
    profile = await managed_profile(db, organization_id)
    if profile is not None and profile.secret_id is not None:
        secret = await _secret_by_id(db, profile.secret_id, organization_id)
        if secret is not None and valid_org_secret(secret, organization_id):
            return BifrostKeyStatus(
                source="organization", hint=secret.hint, profile=profile, secret=secret
            )
    source: KeySource = "deployment" if deployment_key() is not None else "none"
    return BifrostKeyStatus(source=source, profile=profile)


async def key_sources(db: AsyncSession, organization_ids: list[UUID]) -> dict[UUID, KeySource]:
    """`key_status`'s source for many organizations in two queries, for listings."""
    fallback: KeySource = "deployment" if deployment_key() is not None else "none"
    sources: dict[UUID, KeySource] = dict.fromkeys(organization_ids, fallback)
    if not organization_ids:
        return sources
    profiles = (
        await db.scalars(
            select(ModelProfile).where(
                ModelProfile.organization_id.in_(organization_ids),
                ModelProfile.provider == "bifrost",
            )
        )
    ).all()
    bound = {
        profile.organization_id: profile.secret_id
        for profile in profiles
        if is_managed(profile) and profile.secret_id is not None
    }
    if not bound:
        return sources
    secrets = (
        await db.scalars(
            select(OrganizationSecret).where(
                OrganizationSecret.id.in_(bound.values()),
                OrganizationSecret.organization_id.in_(bound.keys()),
            )
        )
    ).all()
    by_id = {secret.id: secret for secret in secrets}
    for organization_id, secret_id in bound.items():
        if secret_id is not None and valid_org_secret(by_id.get(secret_id), organization_id):
            sources[organization_id] = "organization"
    return sources


async def _ensure_for_org(db: AsyncSession, organization_id: UUID) -> bool:
    profiles = (
        await db.scalars(
            select(ModelProfile).where(ModelProfile.organization_id == organization_id)
        )
    ).all()
    managed = next((p for p in profiles if is_managed(p)), None)
    model = settings.BIFROST_MODEL or ""
    if managed is not None:
        # The organization's own key survives the reconcile (#550); a binding
        # that no longer names a valid organization key - deleted rows null
        # themselves, so this is a wrong-purpose or re-scoped row - is
        # cleared rather than spent, and the deployment fallback resumes.
        secret_id = managed.secret_id
        if secret_id is not None:
            secret = await _secret_by_id(db, secret_id, organization_id)
            if not valid_org_secret(secret, organization_id):
                secret_id = None
        changed = (
            managed.model != model
            or managed.secret_id != secret_id
            or managed.base_url is not None
            or managed.runs_without_key
            or managed.api != "chat"
        )
        managed.model = model
        managed.secret_id = secret_id
        managed.base_url = None
        managed.runs_without_key = False
        managed.api = "chat"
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
    """Provision the managed Bifrost profile into one or every organization.

    Only the model gates this (#550): a deployment with no key of its own
    still provisions, so each organization can bring its own key.
    """
    if not settings.BIFROST_MODEL:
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


def _require_settings(ctx: AuthContext) -> None:
    if not ctx.has(Perm.ORG_SETTINGS):
        raise AuthorizationError(
            message="Managing the organization Bifrost key needs org:settings",
            details={"permission": Perm.ORG_SETTINGS.value},
        )


async def set_org_key(db: AsyncSession, ctx: AuthContext, api_key: SecretStr) -> BifrostKeyStatus:
    """Set or rotate this organization's own Bifrost key (#550).

    Creates the vault secret (`Bifrost (organization)`, purpose `bifrost`,
    organization visibility) and binds it to the managed profile, ensuring
    the profile exists first; a key already bound - or an unbound vault row
    of that name and shape - is rotated in place. The secret service audits
    the vault write; the organization audit names the binding change. No
    value reaches either log, only the hint.

    Raises:
        AuthorizationError: Without `org:settings`.
        ConfigurationError: No `BIFROST_MODEL` on this deployment, so there
            is no managed profile to bind a key to.
        AlreadyExistsError: A vault row already holds the reserved name for
            another purpose or shape; it is left alone for its owner to
            rename or delete.
    """
    _require_settings(ctx)
    if not settings.BIFROST_MODEL:
        raise ConfigurationError(
            message="Bifrost is not configured on this deployment (BIFROST_MODEL)"
        )
    from app.services.organization_secret import OrganizationSecretService

    organization_id = ctx.organization_id
    await ensure_bifrost_profiles(db, organization_id)
    profile = await managed_profile(db, organization_id)
    if profile is None:  # pragma: no cover - ensure just provisioned it
        raise ConfigurationError(message="The Bifrost model profile could not be provisioned")
    status = await key_status(db, organization_id)
    value = ApiKeySecret(api_key=api_key)
    secrets = OrganizationSecretService(db)
    rotated = status.secret is not None
    if status.secret is not None:
        secret = await secrets.update(ctx, status.secret.id, value=value, endpoints=[])
    else:
        named = (
            await db.scalars(
                select(OrganizationSecret).where(
                    OrganizationSecret.organization_id == organization_id,
                    OrganizationSecret.name == SECRET_NAME,
                )
            )
        ).one_or_none()
        if named is not None and not valid_org_secret(named, organization_id):
            raise AlreadyExistsError(
                message=(
                    f"A vault entry named '{SECRET_NAME}' already exists for another "
                    "purpose. Rename or delete it, then set the Bifrost key again"
                ),
                details={"name": SECRET_NAME},
            )
        if named is not None:
            secret = await secrets.update(ctx, named.id, value=value, endpoints=[])
        else:
            secret = await secrets.create(
                ctx,
                name=SECRET_NAME,
                value=value,
                description="This organization's key for the managed Bifrost model.",
                purpose=PURPOSE,
                visibility=Visibility.ORG,
                endpoints=[],
            )
    profile.secret_id = secret.id
    profile.base_url = None
    profile.runs_without_key = False
    await db.flush()
    await record_audit(
        db,
        actor_user_id=ctx.subject_id,
        organization_id=organization_id,
        action="organization.bifrost_key_rotated" if rotated else "organization.bifrost_key_set",
        target_type="organization",
        target_id=str(organization_id),
        details={"hint": secret.hint},
    )
    return BifrostKeyStatus(source="organization", hint=secret.hint, profile=profile, secret=secret)


async def remove_org_key(db: AsyncSession, ctx: AuthContext) -> BifrostKeyStatus:
    """Remove this organization's own Bifrost key; the fallback resumes (#550).

    Unbinds the managed profile and deletes the vault secret, so runs spend
    the deployment key again, or refuse when the deployment carries none.
    Deleting the stored copy does not revoke the key at the gateway -
    revoking it in Bifrost is an external step for whoever issued it. A
    binding that does not name a valid organization key is only unbound;
    the row it pointed at is somebody else's and is left alone. Removing
    when nothing is bound changes nothing and records nothing.
    """
    _require_settings(ctx)
    from app.services.organization_secret import OrganizationSecretService

    organization_id = ctx.organization_id
    status = await key_status(db, organization_id)
    profile = status.profile
    if profile is None or profile.secret_id is None:
        return status
    hint = status.secret.hint if status.secret is not None else None
    secret_id = status.secret.id if status.secret is not None else None
    profile.secret_id = None
    await db.flush()
    if secret_id is not None:
        await OrganizationSecretService(db).delete(ctx, secret_id)
    await record_audit(
        db,
        actor_user_id=ctx.subject_id,
        organization_id=organization_id,
        action="organization.bifrost_key_removed",
        target_type="organization",
        target_id=str(organization_id),
        details={"hint": hint} if hint else {},
    )
    source: KeySource = "deployment" if deployment_key() is not None else "none"
    return BifrostKeyStatus(source=source, profile=profile)
