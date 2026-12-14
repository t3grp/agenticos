"""Organization-bound private network connections and their isolated node lifecycle."""

from app.services.network_connections.authority import (
    AuthorizedNetworkTarget,
    authorize_target_use,
)
from app.services.network_connections.facade import NetworkConnectionService
from app.services.network_connections.http_target import (
    HttpTargetResponse,
    NetworkTargetClient,
    NetworkTargetUnavailable,
    ProbeResult,
    probe_target,
    request_target,
)
from app.services.network_connections.protocol import SmbEntry
from app.services.network_connections.secrets import connection_scope
from app.services.network_connections.smb import (
    ShareEntryError,
    ShareUnavailableError,
    SmbShare,
    SmbTarget,
)
from app.services.network_connections.targets import NetworkTargetService

__all__ = [
    "AuthorizedNetworkTarget",
    "HttpTargetResponse",
    "NetworkConnectionService",
    "NetworkTargetClient",
    "NetworkTargetService",
    "NetworkTargetUnavailable",
    "ProbeResult",
    "ShareEntryError",
    "ShareUnavailableError",
    "SmbEntry",
    "SmbShare",
    "SmbTarget",
    "authorize_target_use",
    "connection_scope",
    "probe_target",
    "request_target",
]
