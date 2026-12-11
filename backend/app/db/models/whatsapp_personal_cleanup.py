"""Private, retryable logout state for a personal WhatsApp account."""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

WhatsAppPersonalCleanupState = Literal[
    "pending", "failed", "manual_removal_required", "local_erased"
]


class WhatsAppPersonalCleanup(Base, TimestampMixin):
    """Minimum encrypted material needed to retry one generation's remote logout.

    This record deliberately has no foreign keys to the owner, membership,
    organization, or account: a member or organization removal must not cascade
    away the only state that can still log out a device. Auth state is Vault
    ciphertext, never plaintext. An unconfirmed snapshot expires after the bounded
    retry period; its tombstone remains for manual removal.
    """

    __tablename__ = "whatsapp_personal_cleanups"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "generation", name="uq_whatsapp_personal_cleanup_generation"
        ),
        CheckConstraint(
            "status IN ('pending', 'failed', 'manual_removal_required', 'local_erased')",
            name="ck_whatsapp_personal_cleanup_status",
        ),
        CheckConstraint("secret_key_version >= 1", name="ck_whatsapp_personal_cleanup_key_version"),
        CheckConstraint(
            "last_error_code IS NULL OR last_error_code IN "
            "('logout_unconfirmed', 'bridge_unavailable', 'auth_state_invalid')",
            name="ck_whatsapp_personal_cleanup_error_code",
        ),
        Index(
            "ix_whatsapp_personal_cleanup_owner", "organization_id", "owner_user_id", "created_at"
        ),
        Index("ix_whatsapp_personal_cleanup_due", "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    generation: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    auth_state_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[WhatsAppPersonalCleanupState] = mapped_column(
        String(32), nullable=False, default="pending", server_default="pending"
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    local_erasure_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    start_lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)

    def __repr__(self) -> str:
        return (
            f"<WhatsAppPersonalCleanup(id={self.id}, account_id={self.account_id}, "
            f"status={self.status})>"
        )
