"""Owner-facing contracts for personal WhatsApp account linking."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool

WhatsAppPersonalState = Literal[
    "unlinked",
    "starting",
    "pairing",
    "linked",
    "failed",
    "unlink_pending",
    "unlink_failed",
    "manual_removal_required",
]
WhatsAppPersonalUnlinkStatus = Literal[
    "none", "pending", "failed", "manual_removal_required", "local_erased"
]


class WhatsAppPersonalWarnings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    terms_and_number_ban_risk: StrictBool
    full_server_device_access: StrictBool
    unofficial_protocol_breakage: StrictBool

    def all_accepted(self) -> bool:
        return all(self.model_dump().values())


class WhatsAppPersonalStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: UUID
    consent_version: str
    accepted_warnings: WhatsAppPersonalWarnings


class WhatsAppPersonalStatus(BaseModel):
    """Safe lifecycle summary; no JID, auth state, QR payload, or allowlist."""

    available: bool
    state: WhatsAppPersonalState
    consent_version: str
    qr_expires_at: datetime | None = None
    unlink_status: WhatsAppPersonalUnlinkStatus = "none"
    manual_removal_required: bool = False


class WhatsAppPersonalStartAccepted(BaseModel):
    state: Literal["starting"] = "starting"


class WhatsAppPersonalQr(BaseModel):
    qr_code: str
    expires_at: datetime


class WhatsAppPersonalUnlinkAccepted(BaseModel):
    state: Literal["unlink_pending", "unlink_failed", "manual_removal_required", "unlinked"]
    unlink_status: WhatsAppPersonalUnlinkStatus
    manual_removal_required: bool


class WhatsAppPersonalEraseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_manual_device_removal: StrictBool


class WhatsAppPersonalEraseAccepted(BaseModel):
    state: Literal["unlinked"] = "unlinked"
    unlink_status: Literal["local_erased"] = "local_erased"
    manual_removal_required: Literal[False] = False
