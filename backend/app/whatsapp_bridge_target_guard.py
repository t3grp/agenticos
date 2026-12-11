"""Conservative, bridge-only configuration check; no database connection is made."""

import os
import re
from ipaddress import ip_address

from sqlalchemy.engine import make_url


def require_matching_bridge_targets(runtime_url: str, migration_url: str) -> None:
    """Reject ambiguous targets without exposing supplied URLs in errors.

    This checks configuration, not actual DNS resolution or server identity. Until
    a trusted schema attestation exists, different roles and search-path options
    are refused even though they may legitimately point to the same schema.
    """

    def target(value: str) -> tuple[str, int, str, str]:
        url = make_url(value)
        if url.drivername not in {"postgresql", "postgresql+asyncpg", "postgresql+psycopg2"}:
            raise ValueError
        if not url.host or not url.database or not url.username:
            raise ValueError
        if set(url.query) - {"ssl", "sslmode"} or any(
            not isinstance(v, str) for v in url.query.values()
        ):
            raise ValueError
        host = url.host.lower()
        try:
            host = ip_address(host).compressed
        except ValueError:
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or ".." in host:
                raise ValueError from None
        port = url.port if url.port is not None else 5432
        if not 1 <= port <= 65535 or "/" in url.database or not url.database.strip():
            raise ValueError
        return host, port, url.database, url.username

    def _validate() -> None:
        # libpq can silently change the target or search path using ambient state.
        if any(
            os.environ.get(key)
            for key in (
                "PGHOST",
                "PGHOSTADDR",
                "PGPORT",
                "PGDATABASE",
                "PGUSER",
                "PGSERVICE",
                "PGSERVICEFILE",
                "PGOPTIONS",
            )
        ):
            raise ValueError
        if target(runtime_url) != target(migration_url):
            raise ValueError

    try:
        _validate()
    except Exception:
        raise RuntimeError("Private bridge database target is ambiguous or mismatched") from None
