"""Persistent fencing epoch for the exclusively owned WhatsApp bridge."""

import uuid

from sqlalchemy import BigInteger, CheckConstraint, Integer
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class WhatsAppBridgeOwner(Base):
    __tablename__ = "whatsapp_bridge_owner"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    boot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class WhatsAppBridgeBootHistory(Base):
    __tablename__ = "whatsapp_bridge_boot_history"

    boot_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
