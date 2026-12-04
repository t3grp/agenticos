"""Authenticated private HTTP boundary to the personal WhatsApp bridge."""

import asyncio
from ipaddress import ip_address
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from app.core.config import settings

_MIN_SECRET_BYTES = 32
# The bridge currently keeps generation tombstones only in process memory. A
# worker can resume after the tombstone expires or after a bridge restart, so
# starts stay disabled until durable bridge-side generation authorization lands.
_DURABLE_START_FENCING_IMPLEMENTED = False
# No production ownership topology has been independently verified.
_LOCAL_ERASURE_BOUNDARY_VERIFIED = False


class WhatsAppPersonalBridgeError(Exception):
    """A safe bridge failure code; never contains response bodies or credentials."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _origin(*, starting: bool) -> str:
    """Require explicit HTTPS and exact private-host attestation before connecting."""
    if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED:
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    if starting and (
        not _DURABLE_START_FENCING_IMPLEMENTED or not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED
    ):
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    secret = settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value()
    raw_url = settings.WHATSAPP_PERSONAL_BRIDGE_URL
    if len(secret.encode()) < _MIN_SECRET_BYTES or not raw_url:
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    parsed = urlsplit(raw_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    host = parsed.hostname.lower().rstrip(".")
    allowed_hosts = {
        value.lower().rstrip(".") for value in settings.WHATSAPP_PERSONAL_BRIDGE_PRIVATE_HOSTS
    }
    if host not in allowed_hosts:
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    # DNS names are deliberately refused: an allowlisted hostname can resolve
    # publicly or be rebound between validation and connection. Use a private
    # IP literal with a matching TLS certificate SAN for both start and stop.
    try:
        address = ip_address(host)
    except ValueError:
        raise WhatsAppPersonalBridgeError("bridge_unavailable") from None
    if not (address.is_private or address.is_loopback or address.is_link_local):
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    return f"https://{parsed.netloc}"


def available_for_start() -> bool:
    """Whether protected transport and durable bridge fencing are implemented."""
    if not _DURABLE_START_FENCING_IMPLEMENTED:
        return False
    try:
        _origin(starting=True)
    except WhatsAppPersonalBridgeError:
        return False
    return True


def _boot_id(response: httpx.Response) -> str | None:
    try:
        raw = response.json()["boot_id"]
        if not isinstance(raw, str):
            return None
        return str(UUID(raw))
    except ValueError, KeyError, TypeError:
        return None


class WhatsAppPersonalBridgeClient:
    """Small client for generation-scoped bridge control requests."""

    @staticmethod
    def _headers() -> dict[str, str]:
        secret = settings.WHATSAPP_BRIDGE_SHARED_SECRET.get_secret_value()
        return {"Authorization": f"Bearer {secret}", "Accept": "application/json"}

    async def start(self, account_id: UUID, generation: UUID) -> None:
        origin = _origin(starting=True)
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                boot_response = await client.get(
                    f"{origin}/internal/v1/boot", headers=self._headers()
                )
                if boot_response.status_code != 200:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                boot = _boot_id(boot_response)
                if boot is None:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                response = await client.post(
                    f"{origin}/internal/v1/accounts/{account_id}/start",
                    headers=self._headers(),
                    json={"generation": str(generation), "allowed_chats": [], "boot_id": boot},
                )
        except httpx.HTTPError:
            raise WhatsAppPersonalBridgeError("bridge_unavailable") from None
        if response.status_code not in {200, 202}:
            raise WhatsAppPersonalBridgeError("bridge_unavailable")

    async def send(
        self, account_id: UUID, generation: UUID, chat: str, reply_to: str, text: str
    ) -> str:
        """Submit once; an ambiguous transport failure is never retried here."""
        origin = _origin(starting=True)
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                boot_response = await client.get(
                    f"{origin}/internal/v1/boot", headers=self._headers()
                )
                boot = _boot_id(boot_response) if boot_response.status_code == 200 else None
                if boot is None:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                body = {
                    "generation": str(generation),
                    "boot_id": boot,
                    "chat_id": chat,
                    "reply_to_message_id": reply_to,
                    "text": text,
                }
                # Only a 429 is known to precede a socket write. Retry that
                # same inbound reservation after the bridge pacing interval.
                for attempt in range(4):
                    response = await client.post(
                        f"{origin}/internal/v1/accounts/{account_id}/send",
                        headers=self._headers(),
                        json=body,
                    )
                    if response.status_code != 429:
                        break
                    if attempt == 3:
                        raise WhatsAppPersonalBridgeError("send_rate_limited")
                    await asyncio.sleep(1.5)
        except httpx.HTTPError:
            raise WhatsAppPersonalBridgeError("send_unconfirmed") from None
        if response.status_code != 200:
            raise WhatsAppPersonalBridgeError("send_unconfirmed")
        try:
            result = response.json()
        except ValueError:
            raise WhatsAppPersonalBridgeError("send_unconfirmed") from None
        if not isinstance(result, dict):
            raise WhatsAppPersonalBridgeError("send_unconfirmed")
        message_id = result.get("message_id")
        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 200:
            raise WhatsAppPersonalBridgeError("send_unconfirmed")
        return message_id

    async def local_revocation_closed(self, account_id: UUID, generation: UUID) -> bool:
        """Accept only a current-boot, generation-bound durable local closure proof."""
        origin = _origin(starting=False)
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
                boot_response = await client.get(
                    f"{origin}/internal/v1/boot", headers=self._headers()
                )
                if boot_response.status_code != 200:
                    return False
                boot = _boot_id(boot_response)
                if boot is None:
                    return False
                response = await client.post(
                    f"{origin}/internal/v1/accounts/{account_id}/stop",
                    headers=self._headers(),
                    json={
                        "generation": str(generation),
                        "logout": True,
                        "boot_id": boot,
                        "local_proof": True,
                    },
                )
        except httpx.HTTPError:
            return False
        if response.status_code != 200:
            return False
        try:
            proof = response.json()
        except ValueError:
            return False
        return _LOCAL_ERASURE_BOUNDARY_VERIFIED and proof == {
            "account_id": str(account_id),
            "generation": str(generation),
            "boot_id": boot,
            "revocation": "fsynced",
            "closure": "tracked_closed",
        }

    async def stop(
        self,
        account_id: UUID,
        generation: UUID,
        auth_state: dict[str, object] | None,
    ) -> bool:
        """Return true only for the bridge's independently confirmed logout response."""
        origin = _origin(starting=False)
        body: dict[str, object] = {"generation": str(generation), "logout": True}
        if auth_state is not None:
            body["auth_state"] = auth_state
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                boot_response = await client.get(
                    f"{origin}/internal/v1/boot", headers=self._headers()
                )
                if boot_response.status_code != 200:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                boot = _boot_id(boot_response)
                if boot is None:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                body["boot_id"] = boot
                response = await client.post(
                    f"{origin}/internal/v1/accounts/{account_id}/stop",
                    headers=self._headers(),
                    json=body,
                )
        except httpx.HTTPError:
            raise WhatsAppPersonalBridgeError("bridge_unavailable") from None
        if response.status_code == 202:
            return False
        if response.status_code != 200:
            raise WhatsAppPersonalBridgeError("bridge_unavailable")
        try:
            result = response.json()
        except ValueError:
            raise WhatsAppPersonalBridgeError("bridge_unavailable") from None
        if not isinstance(result, dict) or result.get("state") != "logged_out":
            raise WhatsAppPersonalBridgeError("bridge_unavailable")
        # The protocol does not yet bind durable revocation and socket closure
        # to this generation and boot, so a claimed logout is not sufficient.
        return False
