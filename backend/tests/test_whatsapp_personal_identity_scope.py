"""Personal WhatsApp identities cannot collide across linked accounts."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import UniqueConstraint

from app.db.models.organization import Organization
from app.db.models.whatsapp_personal_account import WhatsAppPersonalAccount
from app.repositories.channel_identity import require_identity_scope
from app.services.channels.identity_scope import identity_scope


def test_personal_whatsapp_requires_an_account_scope():
    with pytest.raises(ValueError, match="account scope"):
        require_identity_scope("whatsapp_personal", "")

    require_identity_scope("whatsapp_personal", str(uuid4()))


def test_identity_scope_uses_the_trusted_channel_bot_id():
    bot_id = uuid4()
    bot = SimpleNamespace(platform="whatsapp_personal", id=bot_id, api_base_url=None)

    assert identity_scope(bot) == {"server_url": str(bot_id)}


def test_personal_whatsapp_schema_is_opt_in_and_owner_bound():
    enabled = Organization.__table__.c.whatsapp_personal_enabled
    account = WhatsAppPersonalAccount.__table__
    foreign_keys = {
        (
            tuple(fk.parent.name for fk in constraint.elements),
            tuple(fk.target_fullname for fk in constraint.elements),
        )
        for constraint in account.foreign_key_constraints
    }

    assert enabled.default is not None and enabled.default.arg is False
    assert enabled.server_default is not None and str(enabled.server_default.arg) == "false"
    assert ("organization_id", "owner_user_id") in {
        tuple(constraint.columns.keys())
        for constraint in account.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert (
        ("organization_id", "owner_user_id"),
        ("organization_members.organization_id", "organization_members.user_id"),
    ) in foreign_keys
