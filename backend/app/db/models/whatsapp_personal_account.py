"""Owner-bound personal WhatsApp session material.

Baileys credentials, the contact allowlist, and pairing QR values are Vault
envelopes. The account ID is reserved for its corresponding ChannelBot identity
in the shared channel pipeline; the bridge never receives a database connection.
"""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

WhatsAppPersonalState = Literal["pairing", "authenticated", "disconnected", "error"]


class WhatsAppPersonalAccount(Base, TimestampMixin):
    """One member's linked-device session in one opted-in organization."""

    __tablename__ = "whatsapp_personal_accounts"
    __table_args__ = (
        UniqueConstraint("organization_id", "owner_user_id", name="uq_whatsapp_personal_org_owner"),
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_members.organization_id", "organization_members.user_id"],
            ondelete="CASCADE",
            name="fk_whatsapp_personal_account_member",
        ),
        CheckConstraint(
            "state IN ('pairing', 'authenticated', 'disconnected', 'error')",
            name="ck_whatsapp_personal_state",
        ),
        CheckConstraint("secret_key_version >= 1", name="ck_whatsapp_personal_key_version"),
        CheckConstraint(
            "(pairing_qr_encrypted IS NULL) = (pairing_qr_expires_at IS NULL)",
            name="ck_whatsapp_personal_pairing_qr_pair",
        ),
        CheckConstraint(
            "last_error_code IS NULL OR last_error_code IN "
            "('state_write_failed', 'callback_failed', 'reconnect_failed', 'bridge_unavailable')",
            name="ck_whatsapp_personal_error_code",
        ),
        Index("ix_whatsapp_personal_org_state", "organization_id", "state"),
    )

    # This UUID will also identify the ChannelBot row when the account is
    # attached to the shared channel pipeline.
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    authorization_generation: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    cleanup_generation: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    """The revoked generation whose cleanup owns this disconnected account."""

    state: Mapped[WhatsAppPersonalState] = mapped_column(
        String(24), nullable=False, default="pairing", server_default=text("'pairing'")
    )
    self_jid: Mapped[str | None] = mapped_column(String(255), nullable=True)
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    bridge_start_lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # These ciphertexts share a key version and the Vault scope bound to org/account/owner.
    auth_state_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    allowed_chats_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    pairing_qr_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    pairing_qr_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Legacy attempts cannot prove which QR values were already served.
    pairing_qr_guard_ready: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    pairing_qr_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pairing_qr_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    # Callers must store the vault's active key version; there is no safe
    # implicit version after a staged key rotation.
    secret_key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)

    def __repr__(self) -> str:
        return (
            f"<WhatsAppPersonalAccount(id={self.id}, organization_id={self.organization_id}, "
            f"state={self.state})>"
        )
