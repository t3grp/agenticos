"""Fixed-scope policy for a future SAP Business One read connection.

This module is deliberately inert: it performs no I/O, opens no connection,
resolves no secret and is wired to no route, capability or catalog entry.
It exists so the security decisions in
``docs/design/sap-b1-read-connection.md`` are executable and testable before
any executor is written. Nothing here can reach a SAP system.

The policy mirrors the reviewed-action shape of
``app.services.app_connections._catalog``: the allowlist is product policy,
not a provider hint. A model may name one predefined query; it may never
supply a destination, company, URL, OData filter, field list or method.
"""

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.exceptions import BadRequestError

_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
_COMPANY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

# The only POSTs a future executor may make. Every data call is a GET.
SESSION_ACTIONS: tuple[Literal["Login", "Logout"], ...] = ("Login", "Logout")


@dataclass(frozen=True)
class SapB1ReadQuery:
    """One predefined read. Adding a query is a code-reviewed policy change."""

    name: str
    entity: str
    # Required field selection, fixed here. Empty only for a count-only query,
    # which returns no record fields at all.
    fields: tuple[str, ...]
    max_rows: int
    count_only: bool = False


# Slice 1 allowlists exactly the bounded verification query from the issue:
# a BusinessPartners count, returning no partner fields. Broader reads need
# their own reviewed entry here, with fields and a small hard row cap.
QUERIES: tuple[SapB1ReadQuery, ...] = (
    SapB1ReadQuery(
        name="business_partners_count",
        entity="BusinessPartners",
        fields=(),
        max_rows=1,
        count_only=True,
    ),
)

_BY_NAME: dict[str, SapB1ReadQuery] = {query.name: query for query in QUERIES}


class SapB1ConnectionConfig(BaseModel):
    """Server-side connection configuration; never model-supplied.

    Holds a vault secret *reference* only. The credential value is resolved
    by a future executor through the vault at call time and must never be
    stored here, logged, or placed in tool arguments. ``enabled`` defaults
    to ``False`` so a saved configuration cannot be used until an operator
    deliberately turns it on after the design's security gates pass.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: str = Field(max_length=2048)
    company_db: str = Field(max_length=128)
    certificate_sha256: str = Field(max_length=64)
    vault_secret_id: UUID
    enabled: bool = False

    @field_validator("origin")
    @classmethod
    def _origin(cls, value: str) -> str:
        if any(ord(char) <= 32 or ord(char) == 127 for char in value):
            raise ValueError("Use a SAP origin without whitespace or control characters")
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.query
            or parts.fragment
            or parts.path not in {"", "/"}
        ):
            raise ValueError("Use the SAP HTTPS origin without a path, credentials or query")
        return value.rstrip("/")

    @field_validator("company_db")
    @classmethod
    def _company_db(cls, value: str) -> str:
        if not _COMPANY.fullmatch(value):
            raise ValueError("Use a company database name without spaces or separators")
        return value

    @field_validator("certificate_sha256")
    @classmethod
    def _fingerprint(cls, value: str) -> str:
        normalized = value.replace(":", "").replace(" ", "").casefold()
        if not _FINGERPRINT.fullmatch(normalized):
            raise ValueError("Use the SHA-256 certificate fingerprint as 64 hex characters")
        return normalized


@dataclass(frozen=True)
class AuthorizedSapB1Read:
    """A read a future executor may perform, with every bound already applied."""

    query: SapB1ReadQuery
    method: Literal["GET"] = "GET"
    row_cap: int = 1


def authorize_read(
    config: SapB1ConnectionConfig, query_name: str, requested_rows: int = 1
) -> AuthorizedSapB1Read:
    """Authorize one predefined read, or refuse. No destination is accepted."""
    if not config.enabled:
        raise BadRequestError(
            message="This SAP connection is not enabled.",
            details={"query": query_name},
        )
    query = _BY_NAME.get(query_name)
    if query is None:
        raise BadRequestError(
            message="This SAP read is not available.",
            details={"query": query_name},
        )
    if requested_rows < 1 or requested_rows > query.max_rows:
        raise BadRequestError(
            message="This SAP read exceeds its row limit.",
            details={"query": query_name, "max_rows": query.max_rows},
        )
    return AuthorizedSapB1Read(query=query, row_cap=requested_rows)


def authorize_session_action(action: str) -> Literal["Login", "Logout"]:
    """Authorize a session POST. Login and Logout are the only ones."""
    if action == "Login":
        return "Login"
    if action == "Logout":
        return "Logout"
    raise BadRequestError(
        message="This SAP session action is not available.",
        details={"action": action},
    )


def audit_fields(
    query_name: str, *, outcome: str, row_count: int | None = None
) -> dict[str, object]:
    """Fields safe to audit or log: no host, company, secret or record data."""
    fields: dict[str, object] = {
        "integration": "sap_b1",
        "query": query_name,
        "outcome": outcome,
    }
    if row_count is not None:
        fields["row_count"] = row_count
    return fields
