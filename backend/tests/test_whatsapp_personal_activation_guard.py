import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.whatsapp_staging import whatsapp_staging_allowed
from app.schemas.channel_bot import ChannelBotCreate

STAGING_FRONTEND = "https://agenticos.t3.group"
STAGING_API = "https://agenticos-api.t3.group"


def test_personal_whatsapp_cannot_be_created_as_generic_channel_bot() -> None:
    with pytest.raises(ValidationError, match="dedicated account-linking flow"):
        ChannelBotCreate(
            platform="whatsapp_personal",
            name="Synthetic test bot",
            token="synthetic-test-token",
        )


def test_personal_whatsapp_gates_default_off() -> None:
    """No deployment enables the bridge or staging pilot by default."""
    for field in (
        "WHATSAPP_PERSONAL_BRIDGE_ENABLED",
        "WHATSAPP_STAGING_ENABLED",
        "WHATSAPP_PERSONAL_STAGING_ACTIVATION",
    ):
        assert Settings.model_fields[field].default is False


@pytest.mark.parametrize(
    ("staging_enabled", "activation", "frontend_url", "public_base_url", "allowed"),
    [
        # The one admitted combination: both switches on, canonical origins.
        (True, True, STAGING_FRONTEND, STAGING_API, True),
        (True, True, STAGING_FRONTEND + "/", STAGING_API + "/", True),
        # Either switch off refuses, however canonical the origins are.
        (False, True, STAGING_FRONTEND, STAGING_API, False),
        (True, False, STAGING_FRONTEND, STAGING_API, False),
        (False, False, STAGING_FRONTEND, STAGING_API, False),
        # Both switches on still refuses every non-staging origin, so the
        # pilot gate can never admit production or a look-alike host.
        (True, True, "https://os.t3.group", "https://os-api.t3.group", False),
        (True, True, STAGING_FRONTEND, "https://os-api.t3.group", False),
        (True, True, "https://os.t3.group", STAGING_API, False),
        (True, True, "http://agenticos.t3.group", STAGING_API, False),
        (True, True, STAGING_FRONTEND + ".example.test", STAGING_API, False),
        (True, True, STAGING_FRONTEND + "/path", STAGING_API, False),
        (True, True, "", "", False),
    ],
)
def test_whatsapp_staging_gate_is_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    staging_enabled: bool,
    activation: bool,
    frontend_url: str,
    public_base_url: str,
    allowed: bool,
) -> None:
    monkeypatch.setattr(settings, "WHATSAPP_STAGING_ENABLED", staging_enabled)
    monkeypatch.setattr(settings, "WHATSAPP_PERSONAL_STAGING_ACTIVATION", activation)
    monkeypatch.setattr(settings, "FRONTEND_URL", frontend_url)
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", public_base_url)
    assert whatsapp_staging_allowed() is allowed
