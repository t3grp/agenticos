"""Organization-bound private network connections and their isolated node lifecycle."""

from app.services.network_connections.facade import NetworkConnectionService
from app.services.network_connections.protocol import SmbEntry
from app.services.network_connections.secrets import connection_scope
from app.services.network_connections.smb import (
    ShareEntryError,
    ShareUnavailableError,
    SmbShare,
    SmbTarget,
)

__all__ = [
    "NetworkConnectionService",
    "ShareEntryError",
    "ShareUnavailableError",
    "SmbEntry",
    "SmbShare",
    "SmbTarget",
    "connection_scope",
]
