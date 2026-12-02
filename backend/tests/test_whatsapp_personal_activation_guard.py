import pytest
from pydantic import ValidationError

from app.schemas.channel_bot import ChannelBotCreate


def test_personal_whatsapp_cannot_be_created_as_generic_channel_bot() -> None:
    with pytest.raises(ValidationError, match="dedicated account-linking flow"):
        ChannelBotCreate(
            platform="whatsapp_personal",
            name="Synthetic test bot",
            token="synthetic-test-token",
        )
