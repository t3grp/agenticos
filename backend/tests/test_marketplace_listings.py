"""Curated listing publish gates and version ordering."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.exceptions import AuthorizationError, BadRequestError
from app.schemas.marketplace import PackageManifest
from app.services.marketplace.listings import (
    _TRANSITIONS,
    publish_listing,
    require_curator,
    version_key,
)


def _manifest(content: str = "rules") -> PackageManifest:
    return PackageManifest.model_validate(
        {
            "package": {
                "id": "com.example.invoice-desk",
                "name": "Invoice Desk",
                "version": "1.2.0",
                "publisher": {"display_name": "T3"},
            },
            "resources": [
                {"kind": "skill", "key": "skill/rules", "name": "rules", "content": content}
            ],
        }
    )


def _ctx(*, admin: bool) -> SimpleNamespace:
    return SimpleNamespace(
        is_app_admin=admin, organization_id=uuid4(), subject_id=uuid4()
    )


def test_version_key_orders_semver() -> None:
    assert version_key("1.10.0") > version_key("1.9.9")
    assert version_key("2.0.0") > version_key("1.99.99")


def test_publish_requires_curator() -> None:
    with pytest.raises(AuthorizationError):
        require_curator(_ctx(admin=False))  # type: ignore[arg-type]


def test_publish_requires_attestation_and_clean_scan() -> None:
    with pytest.raises(BadRequestError):
        asyncio.run(publish_listing(None, _ctx(admin=True), _manifest(), attested=False))  # type: ignore[arg-type]
    with pytest.raises(BadRequestError):
        asyncio.run(
            publish_listing(
                None,  # type: ignore[arg-type]
                _ctx(admin=True),  # type: ignore[arg-type]
                _manifest("key sk-1234567890abcdefghij"),
                attested=True,
            )
        )


def test_listing_state_transitions() -> None:
    assert _TRANSITIONS["listed"] == {"unlisted", "revoked"}
    assert _TRANSITIONS["unlisted"] == {"listed", "revoked"}
    assert _TRANSITIONS["revoked"] == set()
