"""Authenticated private HTTP boundary to the personal WhatsApp bridge."""

import asyncio
import hashlib
import hmac
import json
import ssl
from datetime import UTC, datetime
from ipaddress import ip_address
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from app.core.config import settings
from app.core.whatsapp_staging import whatsapp_staging_allowed

_MIN_SECRET_BYTES = 32
# Staging only: database admission and a durable journal reduce stale starts;
# they cannot make external socket writes atomic with unlink.
_DURABLE_START_FENCING_IMPLEMENTED = True
# No production ownership topology has been independently verified.
_LOCAL_ERASURE_BOUNDARY_VERIFIED = False


class WhatsAppPersonalBridgeError(Exception):
    """A safe bridge failure code; never contains response bodies or credentials."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _origin(*, starting: bool) -> str:
    """Require explicit HTTPS and exact private-host attestation before connecting."""
    if not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED or not whatsapp_staging_allowed():
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    if starting and (
        not _DURABLE_START_FENCING_IMPLEMENTED or not settings.WHATSAPP_PERSONAL_BRIDGE_ENABLED
    ):
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    try:
        secret = settings.whatsapp_bridge_secret("control")
    except ValueError:
        raise WhatsAppPersonalBridgeError("bridge_unavailable") from None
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


def _tls_context() -> ssl.SSLContext:
    ca = settings.WHATSAPP_PERSONAL_BRIDGE_CA_FILE
    certificate = settings.WHATSAPP_PERSONAL_BRIDGE_CLIENT_CERT_FILE
    key = settings.WHATSAPP_PERSONAL_BRIDGE_CLIENT_KEY_FILE
    if not ca or not certificate or not key:
        raise WhatsAppPersonalBridgeError("bridge_unavailable")
    try:
        context = ssl.create_default_context(cafile=ca)
        context.load_cert_chain(certfile=certificate, keyfile=key)
    except (
        OSError,
        ssl.SSLError,
        ValueError,
    ):
        raise WhatsAppPersonalBridgeError("bridge_unavailable") from None
    return context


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
    except (
        ValueError,
        KeyError,
        TypeError,
    ):
        return None


class WhatsAppPersonalBridgeClient:
    """Small client for generation-scoped bridge control requests."""

    @staticmethod
    def _headers(
        method: str, path: str, body: bytes, boot: UUID, account: UUID, generation: UUID
    ) -> dict[str, str]:
        secret = settings.whatsapp_bridge_secret("control").encode()
        request_id = uuid4()
        expires = int(datetime.now(UTC).timestamp()) + 30
        canonical = "\n".join(
            (
                "whatsapp-bridge-v1",
                method,
                path,
                hashlib.sha256(body).hexdigest(),
                str(expires),
                str(boot),
                str(account),
                str(generation),
                str(request_id),
            )
        )
        return {
            "Content-Type": "application/json",
            "x-bridge-request-id": str(request_id),
            "x-bridge-boot-id": str(boot),
            "x-bridge-account-id": str(account),
            "x-bridge-generation": str(generation),
            "x-bridge-expires": str(expires),
            "x-bridge-signature": hmac.new(secret, canonical.encode(), hashlib.sha256).hexdigest(),
        }

    async def _boot(self, client: httpx.AsyncClient, origin: str) -> str | None:
        zero = UUID(int=0)
        path = "/internal/v1/boot"
        response = await client.get(
            origin + path, headers=self._headers("GET", path, b"", zero, zero, zero)
        )
        return _boot_id(response) if response.status_code == 200 else None

    async def _post(
        self,
        client: httpx.AsyncClient,
        origin: str,
        account_id: UUID,
        generation: UUID,
        boot: str,
        operation: str,
        body: dict[str, object],
    ) -> httpx.Response:
        path = f"/internal/v1/accounts/{account_id}/{operation}"
        raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
        return await client.post(
            origin + path,
            content=raw,
            headers=self._headers("POST", path, raw, UUID(boot), account_id, generation),
        )

    async def start(self, account_id: UUID, generation: UUID) -> None:
        origin = _origin(starting=True)
        try:
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=False, verify=_tls_context(), trust_env=False
            ) as client:
                boot = await self._boot(client, origin)
                if boot is None:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                response = await self._post(
                    client,
                    origin,
                    account_id,
                    generation,
                    boot,
                    "start",
                    {"generation": str(generation), "allowed_chats": [], "boot_id": boot},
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
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=False, verify=_tls_context(), trust_env=False
            ) as client:
                boot = await self._boot(client, origin)
                if boot is None:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                body: dict[str, object] = {
                    "generation": str(generation),
                    "boot_id": boot,
                    "chat_id": chat,
                    "reply_to_message_id": reply_to,
                    "text": text,
                }
                # Only a 429 is known to precede a socket write. Retry that
                # same inbound reservation after the bridge pacing interval.
                for attempt in range(4):
                    response = await self._post(
                        client, origin, account_id, generation, boot, "send", body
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

    async def local_revocation_closed(
        self, account_id: UUID, generation: UUID, operation_id: UUID, owner_epoch: int
    ) -> bool:
        """Accept only a current-boot, generation-bound durable local closure proof."""
        origin = _origin(starting=False)
        try:
            async with httpx.AsyncClient(
                timeout=20.0, follow_redirects=False, verify=_tls_context(), trust_env=False
            ) as client:
                boot = await self._boot(client, origin)
                if boot is None:
                    return False
                response = await self._post(
                    client,
                    origin,
                    account_id,
                    generation,
                    boot,
                    "stop",
                    {
                        "generation": str(generation),
                        "logout": True,
                        "boot_id": boot,
                        "local_proof": True,
                        "operation_id": str(operation_id),
                        "owner_epoch": owner_epoch,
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
        operation_id: UUID,
        owner_epoch: int,
    ) -> bool:
        """Return true only for the bridge's independently confirmed logout response."""
        origin = _origin(starting=False)
        body: dict[str, object] = {
            "generation": str(generation),
            "logout": True,
            "operation_id": str(operation_id),
            "owner_epoch": owner_epoch,
        }
        if auth_state is not None:
            body["auth_state"] = auth_state
        try:
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=False, verify=_tls_context(), trust_env=False
            ) as client:
                boot = await self._boot(client, origin)
                if boot is None:
                    raise WhatsAppPersonalBridgeError("bridge_unavailable")
                body["boot_id"] = boot
                response = await self._post(
                    client, origin, account_id, generation, boot, "stop", body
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
