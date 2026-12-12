"""Importer configuration: references to secrets, never secret values.

The Notion token is named, not carried. ``token_vault_ref`` is the id/name of
a vault entry the calling service resolves through ``app/core/vault.py``;
``token_env_name`` is the *name* of an environment variable a deployment
injects. Exactly one may be set, and a value that looks like a token itself
is refused, so a pasted credential cannot end up in a config file, a
checkpoint, a report or a log line.
"""

import os
import re
from dataclasses import dataclass, field

# Databases whose title matches one of these are excluded unless the operator
# removes the pattern explicitly. Matching is case-insensitive substring/regex.
DEFAULT_EXCLUDE_TITLE_PATTERNS: tuple[str, ...] = (
    r"secret",
    r"credential",
    r"password",
    r"passwd",
    r"api[ _-]?key",
    r"access[ _-]?token",
    r"\bvault\b",
    r"private[ _-]?key",
)

# A property with a name like this is never imported into a cell, whatever
# database it sits in: its values are credentials by the owner's own label.
SECRET_PROPERTY_PATTERN = re.compile(
    r"(secret|credential|password|passwd|api[ _-]?key|access[ _-]?token|"
    r"private[ _-]?key|auth[ _-]?token|\bpin\b)",
    re.IGNORECASE,
)

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,127}$")
_VAULT_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{2,254}$")
_TOKEN_VALUE = re.compile(r"^(secret_|ntn_|sk-|ghp_|xox[bap]-)", re.IGNORECASE)


class ConfigError(ValueError):
    """The importer configuration is unsafe or inconsistent."""


@dataclass(frozen=True)
class ImportConfig:
    """One import run's settings. Dry-run is the default and the safe state.

    Writing requires both ``dry_run=False`` and ``write_enabled=True``: two
    independent switches, so flipping one by accident writes nothing.
    """

    token_vault_ref: str | None = None
    token_env_name: str | None = None
    dry_run: bool = True
    write_enabled: bool = False
    exclude_database_ids: frozenset[str] = frozenset()
    exclude_title_patterns: tuple[str, ...] = DEFAULT_EXCLUDE_TITLE_PATTERNS
    # Notion database id -> existing Virtual Table id to adopt instead of
    # creating a new table (data already ported by hand or an earlier tool).
    adopt_existing_tables: dict[str, str] = field(default_factory=dict)
    max_pages_per_database: int | None = None

    def __post_init__(self) -> None:
        if self.token_vault_ref and self.token_env_name:
            raise ConfigError("Set token_vault_ref or token_env_name, not both")
        for name, value in (
            ("token_vault_ref", self.token_vault_ref),
            ("token_env_name", self.token_env_name),
        ):
            if value is not None and _TOKEN_VALUE.match(value):
                raise ConfigError(
                    f"{name} looks like a token value; pass a reference, not the secret"
                )
        if self.token_env_name is not None and not _ENV_NAME.match(self.token_env_name):
            raise ConfigError(
                "token_env_name must be an environment variable name, e.g. NOTION_TOKEN"
            )
        if self.token_vault_ref is not None and not _VAULT_REF.match(self.token_vault_ref):
            raise ConfigError("token_vault_ref must be a vault reference id or name")
        for pattern in self.exclude_title_patterns:
            try:
                re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                raise ConfigError(f"Invalid exclude title pattern {pattern!r}: {exc}") from exc
        if self.max_pages_per_database is not None and self.max_pages_per_database < 1:
            raise ConfigError("max_pages_per_database must be at least 1")

    @property
    def may_write(self) -> bool:
        return self.write_enabled and not self.dry_run

    def resolve_token(self, vault_resolver: object = None) -> str:
        """Resolve the token at call time; it is never stored on the config.

        A vault reference needs the caller's resolver (the service layer owns
        vault access and tenant scope); an env name is read from the process
        environment the deployment injected it into.
        """
        if self.token_env_name:
            token = os.environ.get(self.token_env_name, "")
            if not token:
                raise ConfigError(f"Environment variable {self.token_env_name} is not set")
            return token
        if self.token_vault_ref:
            if not callable(vault_resolver):
                raise ConfigError("token_vault_ref needs a vault resolver from the calling service")
            token = vault_resolver(self.token_vault_ref)
            if not isinstance(token, str) or not token:
                raise ConfigError("Vault resolver returned no token for the configured reference")
            return token
        raise ConfigError("No token reference configured (token_vault_ref or token_env_name)")

    def exclusion_reason(self, database_id: str, title: str) -> str | None:
        """Why this database is excluded, or None when it may be imported."""
        if database_id in self.exclude_database_ids:
            return "explicit exclude list"
        for pattern in self.exclude_title_patterns:
            if re.search(pattern, title, re.IGNORECASE):
                return f"title matches exclude pattern {pattern!r}"
        return None
