"""Durable cleanup intent, retained across uncertain bridge requests."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class WhatsAppCleanupOperation(Base):
    __tablename__ = "whatsapp_cleanup_operations"
    __table_args__ = (
        CheckConstraint("kind IN ('stop', 'erase')", name="kind"),
        CheckConstraint("state IN ('pending', 'uncertain', 'settled')", name="state"),
        Index("ix_whatsapp_cleanup_operations_generation", "account_id", "generation", "state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    cleanup_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    generation: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_epoch: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
