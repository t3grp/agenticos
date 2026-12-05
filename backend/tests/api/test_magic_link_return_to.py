"""Where a magic link lands, and what may be signed into one.

The link answered `/dashboard` for everybody, so which of the three doors
somebody came through still decided where they ended up - the drift #121 removed
on the roles axis and #135 on the provider axis, on the last door that had it
(#1214).

It cannot take #135's fix. That one carries the path in `sessionStorage`, which
is allowed because the OAuth round trip starts and ends in the same tab on this
origin; a magic link is followed from an email - another tab, often another
application, sometimes another browser - where that store is empty by
construction. So the path travels *in the token*, signed, and the request refuses
anything that is not a path on this deployment rather than storing it and
checking later: a token that can be made to hold an arbitrary string is a
stored-redirect surface even when the read is checked.
"""

from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import (
    get_db_session,
    get_mfa_service,
    get_redis,
    get_session_service,
    get_user_service,
)
from app.core.config import settings
from app.core.security import create_magic_link_token
from app.main import app
from app.repositories import deployment_settings_repo, user_repo
from app.schemas.token import Token
from app.services.user import SignInLinkUse, UserService

pytestmark = pytest.mark.anyio

REQUEST = f"{settings.API_V1_STR}/auth/magic-link/request"
VERIFY = f"{settings.API_V1_STR}/auth/magic-link/verify"


class _User:
    def __init__(self) -> None:
        self.id = uuid4()
        self.email = "kacper@example.com"
        self.full_name = "Kacper"
        self.is_active = True
        self.credential_version = 0
        self.totp_secret = None
        # Fork: consuming a link proves the address, and the proof reads
        # the account's password and registration-placement fields.
        self.hashed_password = None
        self.pending_registration_invitation_id = None
        self.joins_default_on_confirmation = False


@pytest.fixture
async def client(
    mock_redis: MagicMock, mock_db_session, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[AsyncClient]:
    monkeypatch.setattr(deployment_settings_repo, "get", AsyncMock(return_value=None))
    service = MagicMock()
    service.mail_magic_link = AsyncMock()
    user = _User()
    service.consume_magic_link_token = AsyncMock(return_value=SignInLinkUse(user, None))
    monkeypatch.setattr(user_repo, "lock_for_authentication", AsyncMock(return_value=user))
    sessions = MagicMock()
    # The merged verify mints through the MFA service, not the session
    # service's issue_tokens: mock the MFA boundary, not the session store.
    mfa = MagicMock()
    mfa.lock_sign_in = AsyncMock(side_effect=lambda signed_in_user: signed_in_user)
    mfa.start_sign_in = AsyncMock(return_value=None)
    mfa.tokens = AsyncMock(
        return_value=Token(access_token="access-token", refresh_token="refresh-token")
    )
    app.dependency_overrides[get_user_service] = lambda: service
    app.dependency_overrides[get_session_service] = lambda: sessions
    app.dependency_overrides[get_mfa_service] = lambda: mfa
    app.dependency_overrides[get_redis] = lambda: mock_redis
    app.dependency_overrides[get_db_session] = lambda: mock_db_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        ac.mfa = mfa  # ty: ignore[unresolved-attribute]
        ac.service = service  # ty: ignore[unresolved-attribute]
        yield ac
    app.dependency_overrides.clear()


class TestWhatMayBeSignedIntoALink:
    async def test_a_path_on_this_deployment_reaches_the_service(self, client: AsyncClient) -> None:
        response = await client.post(
            REQUEST, json={"email": "kacper@example.com", "return_to": "/agents/a-1"}
        )

        assert response.status_code == 200
        service = client.service  # ty: ignore[unresolved-attribute]
        assert service.mail_magic_link.await_args.kwargs["return_to"] == "/agents/a-1"

    async def test_a_request_with_no_path_asks_for_none(self, client: AsyncClient) -> None:
        response = await client.post(REQUEST, json={"email": "kacper@example.com"})

        assert response.status_code == 200
        service = client.service  # ty: ignore[unresolved-attribute]
        assert service.mail_magic_link.await_args.kwargs["return_to"] is None

    @pytest.mark.parametrize(
        "path",
        [
            pytest.param("https://evil.example", id="absolute"),
            pytest.param("//evil.example", id="protocol_relative"),
            pytest.param("/\\evil.example", id="backslash"),
            pytest.param("/\tevil", id="control_character"),
            pytest.param("agents", id="relative"),
        ],
    )
    async def test_anything_else_is_refused_before_it_is_signed(
        self, client: AsyncClient, path: str
    ) -> None:
        """Refused at the request, not merely ignored at the landing: the value
        is signed into a token that arrives by email, so the shortest life it can
        have is none."""
        response = await client.post(
            REQUEST, json={"email": "kacper@example.com", "return_to": path}
        )

        assert response.status_code == 422
        assert [problem["field"] for problem in response.json()["error"]["details"]["fields"]] == [
            "return_to"
        ]
        service = client.service  # ty: ignore[unresolved-attribute]
        service.mail_magic_link.assert_not_awaited()


class TestTheLandingIsToldWhereItWasHeaded:
    async def test_the_verify_answers_with_the_path(self, client: AsyncClient) -> None:
        service = client.service  # ty: ignore[unresolved-attribute]
        service.consume_magic_link_token = AsyncMock(
            return_value=SignInLinkUse(_User(), "/agents/a-1")
        )

        response = await client.post(VERIFY, json={"token": "a" * 20})

        assert response.status_code == 200
        assert response.json()["return_to"] == "/agents/a-1"

    async def test_a_link_minted_without_one_answers_null(self, client: AsyncClient) -> None:
        response = await client.post(VERIFY, json={"token": "a" * 20})

        assert response.status_code == 200
        assert response.json()["return_to"] is None


class TestTheTokenCarriesIt:
    async def test_the_path_survives_the_round_trip(self, mock_db_session) -> None:
        """Signed, so it cannot be edited between the email and the landing."""
        user = _User()
        service = UserService(mock_db_session)
        token = create_magic_link_token(
            subject=str(user.id),
            return_to="/agents/a-1",
            email=user.email,
            nonce="n-1",
            credential_version=0,
        )

        with pytest.MonkeyPatch.context() as patched:
            # The consume reads without a row lock (the claim re-validates
            # nonce, credential version and active flag in its write
            # predicate), so the plain read is the one to stub.
            patched.setattr(user_repo, "get_by_id", AsyncMock(return_value=user))
            patched.setattr(user_repo, "claim_magic_link", AsyncMock(return_value=True))
            used = await service.consume_magic_link_token(token)

        assert used.user is user
        assert used.return_to == "/agents/a-1"

    async def test_a_token_with_no_return_path_answers_none(self, mock_db_session) -> None:
        user = _User()
        service = UserService(mock_db_session)
        token = create_magic_link_token(
            subject=str(user.id), email=user.email, nonce="n-1", credential_version=0
        )

        with pytest.MonkeyPatch.context() as patched:
            # The consume reads without a row lock (the claim re-validates
            # nonce, credential version and active flag in its write
            # predicate), so the plain read is the one to stub.
            patched.setattr(user_repo, "get_by_id", AsyncMock(return_value=user))
            patched.setattr(user_repo, "claim_magic_link", AsyncMock(return_value=True))
            used = await service.consume_magic_link_token(token)

        assert used.return_to is None


@pytest.mark.parametrize("address", [None, "previous@example.com", "kacper@example.com"])
async def test_only_the_address_bound_link_proves_this_sessions_current_mailbox(client, address):
    service = client.service  # ty: ignore[unresolved-attribute]
    user = _User()
    service.consume_magic_link_token = AsyncMock(return_value=SignInLinkUse(user, None))
    token = create_magic_link_token(str(user.id), email=address)
    response = await client.post(VERIFY, json={"token": token})
    assert response.status_code == 200
    mfa = client.mfa  # ty: ignore[unresolved-attribute]
    assert mfa.tokens.await_args.kwargs["proved_email"] == (
        user.email if address == user.email else None
    )
