"""Fail-closed configuration identity for the personal WhatsApp staging pilot."""

from app.core.config import settings


def whatsapp_staging_allowed() -> bool:
    """Allow only explicitly enabled, canonical agenticos-demo origins."""
    return (
        settings.WHATSAPP_STAGING_ENABLED
        and settings.WHATSAPP_PERSONAL_STAGING_ACTIVATION
        and settings.FRONTEND_URL.rstrip("/") == "https://agenticos.t3.group"
        and settings.PUBLIC_BASE_URL.rstrip("/") == "https://agenticos-api.t3.group"
    )
