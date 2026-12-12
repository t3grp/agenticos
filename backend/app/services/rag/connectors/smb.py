"""Read a whole share through one authorized organization connection and device."""

import asyncio
import hashlib
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import ClassVar
from urllib.parse import quote
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.exceptions import BadRequestError
from app.core.secret_kinds import SecretKind, SmbAccountSecret
from app.services.network_connections.smb import SmbShare, SmbTarget
from app.services.rag.connectors import (
    BaseSyncConnector,
    ConfigRefusal,
    ConnectorConfig,
    RemoteFile,
    RemoteListing,
    SyncCredential,
)
from app.services.rag.remote_limits import MAX_LISTING_SECONDS, ListingBudget

DEFAULT_SKIP_GLOBS = (
    "#recycle",
    "*Backup Folder*",
    "*Backup*",
    "*.zip",
    "*.7z",
    "*.rar",
    "*.tar",
    "*.gz",
    "*.bz2",
    "*.xz",
    "*.mp4",
    "*.mkv",
    "*.avi",
    "*.mov",
    "*.wmv",
    "*.webm",
    "*.mpeg",
    "*.mpg",
)


# How many skipped names the audit record samples; the count itself is exact.
SKIPPED_SAMPLE_LIMIT = 5


def _shown(path: str) -> str:
    """A skipped entry's path as a report may quote it: printable and bounded."""
    cleaned = "".join(char if 32 <= ord(char) != 127 else "�" for char in path)
    return cleaned[:160]


def _component(value: str) -> str:
    if (
        not value
        or value in {".", ".."}
        or len(value.encode("utf-8")) > 1024
        or any(ord(char) < 32 or ord(char) == 127 or char in '/\\:*?"<>|' for char in value)
        or value.endswith((" ", "."))
    ):
        raise ValueError("Use a single safe file or folder name.")
    return value


def _relative(value: str) -> str:
    if len(value.encode("utf-8")) > 4096 or (value and len(value.split("/")) > 64):
        raise ValueError("The folder path is too long.")
    if value:
        for component in value.split("/"):
            _component(component)
    return value


class SmbConfig(BaseModel):
    """Source location only; the server account comes from the vault."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    connection_id: UUID = Field(title="Network connection")
    peer_id: str = Field(min_length=1, max_length=256, title="Device")
    share: str = Field(title="Share")
    skip_globs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_SKIP_GLOBS), max_length=100, title="Skip patterns"
    )

    @field_validator("share", "peer_id")
    @classmethod
    def safe_component(cls, value: str) -> str:
        return _component(value)

    @field_validator("skip_globs")
    @classmethod
    def bounded_patterns(cls, value: list[str]) -> list[str]:
        if any(not pattern or len(pattern) > 256 for pattern in value):
            raise ValueError("Skip patterns must contain between 1 and 256 characters.")
        return value


class SmbConnector(BaseSyncConnector):
    """Keep one leased share session for a complete listing and its downloads."""

    CONNECTOR_TYPE: ClassVar[str] = "smb"
    DISPLAY_NAME: ClassVar[str] = "Network share (Tailscale)"
    SECRET_KIND: ClassVar[SecretKind] = SecretKind.SMB_ACCOUNT
    CONFIG_MODEL: ClassVar[type[BaseModel]] = SmbConfig

    def __init__(self) -> None:
        self._share: SmbShare | None = None
        self._config: SmbConfig | None = None
        # Entries the last listing skipped as unsafe, colliding or over the
        # path limits, for the sync's audit record (#310).
        self.skipped_unsafe_count = 0
        self.skipped_unsafe_sample: list[str] = []

    async def validate_config(self, config: ConnectorConfig) -> ConfigRefusal | None:
        try:
            SmbConfig.model_validate(config)
        except ValidationError as exc:
            error = exc.errors(include_url=False, include_input=False)[0]
            return ConfigRefusal(message=error["msg"], field=str(error["loc"][0]))
        return None

    async def bind(
        self,
        organization_id: UUID,
        config: ConnectorConfig,
        credential: SyncCredential | None,
        *,
        authorize: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Open a source after the caller has authorized its organization binding."""
        parsed = SmbConfig.model_validate(config)
        if not isinstance(credential, SmbAccountSecret):
            raise BadRequestError(
                message="A network share source needs a file server account from the Vault."
            )
        await self.aclose()
        target = SmbTarget(
            peer_id=parsed.peer_id,
            share=parsed.share,
            username=credential.username,
            password=credential.password,
            domain=credential.domain,
        )
        if authorize is None:
            share = SmbShare(
                organization_id=organization_id, connection_id=parsed.connection_id, target=target
            )
        else:
            share = SmbShare(
                organization_id=organization_id,
                connection_id=parsed.connection_id,
                target=target,
                authorize=authorize,
            )
        try:
            await share.open()
        except BaseException:
            await share.close()
            raise
        self._share, self._config = share, parsed

    async def check_authority(self) -> None:
        """Recheck the retained source binding before the sync commits removals."""
        if self._share is None:
            raise BadRequestError(
                message="The network share source has no matching authorized session."
            )
        await self._share.check_authority()

    def _bound(self, config: ConnectorConfig) -> tuple[SmbShare, SmbConfig]:
        if (
            self._share is None
            or self._config is None
            or SmbConfig.model_validate(config) != self._config
        ):
            raise BadRequestError(
                message="The network share source has no matching authorized session."
            )
        return self._share, self._config

    @staticmethod
    def _source_path(config: SmbConfig, path: str) -> str:
        parts = [str(config.connection_id), config.peer_id, config.share]
        if path:
            parts.append(path)
        return "smb://" + "/".join(quote(part, safe="/") for part in parts)

    async def list_files(
        self, config: ConnectorConfig, credential: SyncCredential | None
    ) -> RemoteListing:
        share, parsed = self._bound(config)
        budget = ListingBudget()
        files: list[RemoteFile] = []
        problems: list[str] = []
        self.skipped_unsafe_count = 0
        self.skipped_unsafe_sample = []
        directories = [""]
        async with asyncio.timeout(MAX_LISTING_SECONDS):
            while directories:
                path = directories.pop()
                budget.observe_page()
                entries, truncated = await share.list(path)
                if truncated:
                    raise BadRequestError(
                        message="The share listing is incomplete. Use a smaller dedicated share."
                    )
                # One stray name must not block the whole share (#310): an
                # unsafe, colliding or over-limit entry is skipped and
                # reported, and the listing is incomplete so nothing it
                # might have held is removed. Every entry of a colliding
                # group goes, since picking one would let broker order
                # decide which content the collection holds. A truncated
                # listing above still fails the run outright.
                normalized_counts: dict[str, int] = {}
                for entry in entries:
                    try:
                        _component(entry.name)
                    except ValueError:
                        continue
                    normalized = unicodedata.normalize("NFC", entry.name).casefold()
                    normalized_counts[normalized] = normalized_counts.get(normalized, 0) + 1
                for entry in entries:
                    relative = f"{path}/{entry.name}" if path else entry.name
                    normalized = unicodedata.normalize("NFC", entry.name).casefold()
                    reason: str | None = None
                    try:
                        _component(entry.name)
                    except ValueError:
                        reason = "an unsafe file or folder name"
                    if reason is None and normalized_counts.get(normalized, 0) > 1:
                        reason = "a name colliding with another entry"
                    if reason is None:
                        try:
                            _relative(relative)
                        except ValueError:
                            reason = "a path beyond the supported limits"
                    if reason is not None:
                        budget.observe(entry.size, downloadable=False)
                        self.skipped_unsafe_count += 1
                        if len(self.skipped_unsafe_sample) < SKIPPED_SAMPLE_LIMIT:
                            self.skipped_unsafe_sample.append(_shown(relative))
                        problems.append(
                            f"Skipped {_shown(relative)}: it has {reason}. "
                            "Rename it on the share to sync it."
                        )
                        continue
                    skipped = entry.reparse or any(
                        fnmatchcase(normalized, pattern.casefold())
                        or fnmatchcase(
                            unicodedata.normalize("NFC", relative).casefold(), pattern.casefold()
                        )
                        for pattern in parsed.skip_globs
                    )
                    budget.observe(entry.size, downloadable=not skipped and not entry.dir)
                    if skipped:
                        continue
                    if entry.dir:
                        directories.append(relative)
                    else:
                        files.append(
                            RemoteFile(
                                id=relative,
                                name=entry.name,
                                size=entry.size,
                                revision=str(entry.modified_ns),
                                modified_at=datetime.fromtimestamp(
                                    entry.modified_ns / 1_000_000_000, UTC
                                ),
                                source_path=self._source_path(parsed, relative),
                            )
                        )
        return RemoteListing(files=files, complete=not problems, problems=problems)

    async def download_file(
        self,
        file: RemoteFile,
        dest_dir: Path,
        config: ConnectorConfig | None = None,
        credential: SyncCredential | None = None,
    ) -> Path:
        # Keep the original display name while the base confines and budgets a
        # unique staging name for files with the same basename in two folders.
        staging_name = (
            hashlib.sha256(file.source_path.encode()).hexdigest() + PurePosixPath(file.id).suffix
        )
        return await super().download_file(
            file.model_copy(update={"name": staging_name}), dest_dir, config, credential
        )

    async def _fetch(
        self,
        file: RemoteFile,
        dest_path: Path,
        config: ConnectorConfig,
        credential: SyncCredential | None,
    ) -> None:
        share, parsed = self._bound(config)
        try:
            _relative(file.id)
        except ValueError:
            raise BadRequestError(message="The share file path is not allowed.") from None
        if not file.id or file.source_path != self._source_path(parsed, file.id):
            raise BadRequestError(message="The file does not belong to the selected share source.")
        allowance = self._allowance(file)
        with dest_path.open("wb") as handle:

            def sink(chunk: bytes) -> None:
                allowance.consume(len(chunk))
                handle.write(chunk)

            await share.read(file.id, max_bytes=allowance.max_bytes, sink=sink)

    async def aclose(self) -> None:
        share, self._share = self._share, None
        self._config = None
        if share is not None:
            await share.close()
