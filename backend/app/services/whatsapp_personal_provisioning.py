"""Provision the owner-bound records for a personal WhatsApp channel.

This internal service has no HTTP route: callers must first provide the deferred
consent UI and deployment controls. It does not open a socket or send a message.
"""

import json
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.system_agents import refuse_system_agent
from app.core.audit import current_impersonator, record_audit
from app.core.exceptions import AlreadyExistsError, AuthorizationError, BadRequestError
from app.core.permissions import AuthContext, Perm
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.repositories import agent_exposure_repo
from app.repositories import whatsapp_personal_provisioning as provisioning_repo
from app.services.agent_registry import AgentRegistryService
from app.services.channel_bot import seal_bot_token
from app.services.personal_model_surfaces import require_organization_agent

CONSENT_VERSION = "personal-whatsapp-v1"


class WhatsAppPersonalProvisioningService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def provision(
        self, ctx: AuthContext, *, agent_id: UUID, consent_version: str, consent_accepted: bool
    ) -> WhatsAppPersonalAccount:
        """Create a channel for the authenticated owner, never a caller-selected user."""
        if (
            ctx.user_id is None
            or ctx.api_key_id is not None
            or ctx.key_scopes is not None
            or ctx.key_internal
            or ctx.source_run_id is not None
            or ctx.source_conversation_id is not None
            or ctx.fired_as_creator is not None
            or ctx.routine_id is not None
            or ctx.routine_source_policy_id is not None
            or ctx.routine_dispatch_id is not None
            or ctx.routine_activation_id is not None
            or ctx.subject_is_publisher_fallback
            or ctx.channel_identity_id is not None
            or ctx.is_impersonated
            or ctx.is_workflow
            or current_impersonator() is not None
            or not await provisioning_repo.eligible_owner(
                self.db, organization_id=ctx.organization_id, user_id=ctx.user_id
            )
        ):
            raise AuthorizationError(message="Personal WhatsApp is unavailable")
        if not consent_accepted or consent_version != CONSENT_VERSION:
            raise BadRequestError(message="Personal WhatsApp consent is required")
        if await provisioning_repo.existing(
            self.db, organization_id=ctx.organization_id, user_id=ctx.user_id
        ):
            raise AlreadyExistsError(message="A personal WhatsApp account already exists")
        agent = await AgentRegistryService(self.db).get(ctx, agent_id, perm=Perm.AGENTS_PUBLISH)
        await require_organization_agent(self.db, ctx, agent_id)
        refuse_system_agent(agent, action="a channel")
        # This routing envelope contains no credential and remains Vault-sealed.
        account_id, generation = uuid4(), uuid4()
        marker = json.dumps(
            {
                "version": 1,
                "account_id": str(account_id),
                "generation": str(generation),
                "organization_id": str(ctx.organization_id),
                "owner_user_id": str(ctx.user_id),
            },
            separators=(",", ":"),
        )
        sealed = seal_bot_token(marker, organization_id=ctx.organization_id)
        account = await provisioning_repo.create_pair(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            consent_version=consent_version,
            token_encrypted=sealed.ciphertext,
            secret_key_version=sealed.key_version,
            account_id=account_id,
            generation=generation,
        )
        await agent_exposure_repo.create(
            self.db,
            organization_id=ctx.organization_id,
            agent_id=agent.id,
            surface="whatsapp_personal",
            channel_bot_id=account.id,
            created_by_user_id=ctx.user_id,
            tools=[],
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            action="channel_bot.created",
            target_type="channel_bot",
            target_id=str(account.id),
            details={"platform": "whatsapp_personal"},
        )
        return account
