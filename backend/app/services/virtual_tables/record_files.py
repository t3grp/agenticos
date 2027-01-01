"""Files attached to a record: file-column binaries (#472), shared with page attachments.

One store for every binary a record holds. A `file` column's cell lists the
ids of rows in `virtual_table_record_files` whose `column_id` names that
column; a record-page attachment (#388 slice 3) is the same row with
`column_id` NULL, so #449 rebases onto this table instead of keeping a
second attachment system. Bytes live in general file storage under
`table-attachments/{organization}/{table}/{record}/...` - the prefix
#449 chose - so record delete, table purge and organization purge each
queue one prefix delete in the durable cleanup job, and no enumeration of
paths can miss an object. The metadata row is the authority record.

Access follows the record on every request, range and preview included:
table access, the row policy and per-record grants, rechecked against the
caller - never the table alone, never an app binding's owner, and never
possession of the URL. That trusted record association is what table
images lack, which is why #466 keeps them behind unrestricted row
visibility while these files may be read by exactly who may see the row.

Types are an allowlist decided by extension *and* magic bytes, never by
the declared content type. Script-bearing types (HTML, SVG, JS, CSS, XML)
are refused outright rather than merely forced to download; the stored
filename's extension is server-normalized from the validated type because
the serving layer decides inline vs attachment by suffix. Replacing a file
uploads a new row with a new SHA-256; bytes are never mutated in place, so
a downstream verdict (for example a malware scan) binds to exact bytes.

Every knob is a parameter with three layers, resolved in one place
(:func:`effective_file_policy`): the column's own setting, the
organization's cap, and the platform ceiling - the effective value is the
smallest of the three. Allowed types narrow the same way by intersection:
column list, organization list, platform list. No parameter widens
anything: a column or organization asking for more than the platform
allows gets the platform, and script-bearing types stay refused whatever
is configured, because they are not in the platform list to intersect with.

Retention is explicit and lives in the organization's retention policy:
the `table_files` class of `organizations.retention_days` (with the
deployment defaults and ceilings that policy already resolves) caps the
column's `file_retention_days`. A file dies with its record unless a
period is stated at either layer, in which case `expires_at` is stamped
at upload with the shorter period and the retention sweep removes row,
object and cell reference together; an organization shortening its period
later reaches older files through the sweep's age cutoff. Removing an id
from a cell does not delete bytes; discard does, and only for a file no
cell references.
"""

import asyncio
import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import IO, Literal
from uuid import UUID, uuid4

from app.core.background import spawn_after_rollback
from app.core.exceptions import AuthorizationError, BadRequestError, NotFoundError
from app.core.permissions import AuthContext, Perm
from app.db.models.virtual_table import VirtualTable, VirtualTableRecord, VirtualTableRecordFile
from app.repositories import virtual_table_repo
from app.schemas.virtual_table import (
    PLATFORM_FILE_MAX_BYTES,
    PLATFORM_FILE_MAX_PER_CELL,
    PLATFORM_FILE_RETENTION_DAYS,
    RECORD_FILE_EXTENSIONS,
    ColumnDef,
    RecordFileRead,
)
from app.services.file_storage import delete_files_best_effort, get_file_storage, sniff_image_header
from app.services.virtual_tables import quotas
from app.services.virtual_tables._base import Operations
from app.services.virtual_tables.record_access import can_write_record
from app.services.virtual_tables.row_policy import may_view_row

MAX_RECORD_FILE_BYTES = PLATFORM_FILE_MAX_BYTES
"""The platform ceiling for one record file; column and org may set lower caps."""

RecordFileKind = Literal["image", "video", "audio", "file"]

# Extension -> (canonical mime, kind). Images are included here, unlike page
# attachments: a scanned document is the file column's core case, and the
# record association above is what makes serving it safe under row policy.
RECORD_FILE_TYPES: dict[str, tuple[str, RecordFileKind]] = {
    "png": ("image/png", "image"),
    "jpg": ("image/jpeg", "image"),
    "jpeg": ("image/jpeg", "image"),
    "gif": ("image/gif", "image"),
    "webp": ("image/webp", "image"),
    "mp4": ("video/mp4", "video"),
    "webm": ("video/webm", "video"),
    "mp3": ("audio/mpeg", "audio"),
    "wav": ("audio/wav", "audio"),
    "m4a": ("audio/mp4", "audio"),
    "ogg": ("audio/ogg", "audio"),
    "pdf": ("application/pdf", "file"),
    "txt": ("text/plain", "file"),
    "md": ("text/markdown", "file"),
    "csv": ("text/csv", "file"),
    "doc": ("application/msword", "file"),
    "xls": ("application/vnd.ms-excel", "file"),
    "ppt": ("application/vnd.ms-powerpoint", "file"),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "file",
    ),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "file",
    ),
    "pptx": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "file",
    ),
    "odt": ("application/vnd.oasis.opendocument.text", "file"),
    "ods": ("application/vnd.oasis.opendocument.spreadsheet", "file"),
    "odp": ("application/vnd.oasis.opendocument.presentation", "file"),
    "zip": ("application/zip", "file"),
}

assert set(RECORD_FILE_TYPES) == set(RECORD_FILE_EXTENSIONS), (
    "the schema's platform extension list and the magic-byte table drifted"
)

_ZIP_CONTAINER = frozenset({"zip", "docx", "xlsx", "pptx", "odt", "ods", "odp"})
_OLE_CONTAINER = frozenset({"doc", "xls", "ppt"})
_TEXT = frozenset({"txt", "md", "csv"})
_IMAGES = frozenset({"png", "jpg", "jpeg", "gif", "webp"})

_UNSAFE_STEM = re.compile(r"[^\w.\- ]+", re.UNICODE)


@dataclass(frozen=True)
class ValidatedRecordFile:
    filename: str
    mime_type: str
    kind: RecordFileKind


@dataclass(frozen=True)
class EffectiveFilePolicy:
    """What one file column actually accepts, after every layer has spoken."""

    max_bytes: int
    max_per_cell: int
    retention_days: int | None
    allowed_extensions: frozenset[str]


def effective_file_policy(
    column: ColumnDef,
    *,
    org_max_bytes: int | None = None,
    org_max_per_cell: int | None = None,
    org_allowed_extensions: Collection[str] | None = None,
    org_retention_days: int | None = None,
) -> EffectiveFilePolicy:
    """The smallest of column, organization cap and platform ceiling, per knob.

    An unset column limit reads as its default (10 files, 50 MiB), so an
    organization cap above the default changes nothing until the column
    asks for more. Retention is the exception: unset at both layers means
    keep with the record, and the platform ceiling only caps a period
    somebody actually stated. Types intersect, so each layer can only
    refuse more than the one above it.
    """
    from app.services.virtual_tables.types import MAX_FILES

    stated_retention = [
        days for days in (column.file_retention_days, org_retention_days) if days is not None
    ]
    allowed = set(RECORD_FILE_TYPES)
    if column.file_allowed_extensions is not None:
        allowed &= set(column.file_allowed_extensions)
    if org_allowed_extensions is not None:
        allowed &= set(org_allowed_extensions)
    return EffectiveFilePolicy(
        max_bytes=min(
            column.file_max_bytes or MAX_RECORD_FILE_BYTES,
            org_max_bytes or MAX_RECORD_FILE_BYTES,
            MAX_RECORD_FILE_BYTES,
        ),
        max_per_cell=min(
            column.file_limit or MAX_FILES,
            org_max_per_cell or PLATFORM_FILE_MAX_PER_CELL,
            PLATFORM_FILE_MAX_PER_CELL,
        ),
        retention_days=(
            min(*stated_retention, PLATFORM_FILE_RETENTION_DAYS) if stated_retention else None
        ),
        allowed_extensions=frozenset(allowed),
    )


async def org_file_policy(db, organization_id: UUID, column: ColumnDef) -> EffectiveFilePolicy:
    """`effective_file_policy` with this organization's caps and retention read.

    The retention period is the resolved `table_files` class - the
    organization's own setting against the deployment's defaults and
    ceilings, by the one resolver that policy has - so a deployment
    ceiling shortens record files exactly as it shortens every other
    class, and no second retention arithmetic grows here.
    """
    from app.core.retention import effective_policy
    from app.repositories import deployment_settings_repo, organization_repo

    organization = await organization_repo.get_by_id(db, organization_id)
    if organization is None:
        return effective_file_policy(column)
    settings_row = await deployment_settings_repo.get(db)
    retention = effective_policy(
        organization=organization.retention_days,
        defaults=getattr(settings_row, "retention_defaults", None),
        ceilings=getattr(settings_row, "retention_max_days", None),
        audit_floor_days=getattr(settings_row, "audit_retention_floor_days", None),
    )["table_files"]
    return effective_file_policy(
        column,
        org_max_bytes=organization.table_file_max_bytes,
        org_max_per_cell=organization.table_file_max_per_cell,
        org_allowed_extensions=organization.table_file_allowed_extensions,
        org_retention_days=retention,
    )


def record_file_prefix(
    organization_id: UUID, table_id: UUID | None = None, record_id: UUID | None = None
) -> str:
    """The storage prefix one scope's record-file bytes live under."""
    prefix = f"table-attachments/{organization_id}"
    if table_id is not None:
        prefix = f"{prefix}/{table_id}"
    if record_id is not None:
        prefix = f"{prefix}/{record_id}"
    return prefix


def record_file_url(
    *,
    organization_id: UUID,
    table_id: UUID,
    record_id: UUID,
    column_id: UUID,
    file_id: UUID,
    filename: str,
) -> str:
    """Where the console reads a record file; a media element cannot send headers.

    The filename leaf names the download and carries the validated
    extension the renderer and serving layer type it by. The address
    grants nothing: the backend rechecks the record's authority.
    """
    return (
        f"/api/tables/{table_id}/records/{record_id}/files/{column_id}/"
        f"{file_id}/{filename}?organization_id={organization_id}"
    )


def record_file_read(row: VirtualTableRecordFile, *, organization_id: UUID) -> RecordFileRead:
    """One file as metadata, with no storage details in JSON."""
    assert row.column_id is not None  # page attachments have no column read model
    return RecordFileRead(
        id=row.id,
        column_id=row.column_id,
        filename=row.filename,
        mime_type=row.mime_type,
        size=row.size,
        sha256=row.sha256,
        url=record_file_url(
            organization_id=organization_id,
            table_id=row.table_id,
            record_id=row.record_id,
            column_id=row.column_id,
            file_id=row.id,
            filename=row.filename,
        ),
        uploaded_by=row.created_by,
        uploaded_at=row.created_at,
        expires_at=row.expires_at,
    )


def _magic_ok(extension: str, header: bytes) -> bool:
    if extension in _IMAGES:
        return sniff_image_header(header) == RECORD_FILE_TYPES[extension][0]
    if extension in ("mp4", "m4a"):
        return len(header) >= 8 and header[4:8] == b"ftyp"
    if extension == "webm":
        return header.startswith(b"\x1a\x45\xdf\xa3")
    if extension == "mp3":
        return header.startswith(b"ID3") or (
            len(header) >= 2 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0
        )
    if extension == "wav":
        return header.startswith(b"RIFF") and header[8:12] == b"WAVE"
    if extension == "ogg":
        return header.startswith(b"OggS")
    if extension == "pdf":
        return header.startswith(b"%PDF-")
    if extension in _ZIP_CONTAINER:
        return header.startswith(b"PK\x03\x04")
    if extension in _OLE_CONTAINER:
        return header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if extension in _TEXT:
        if b"\x00" in header:
            return False
        try:
            # The last bytes may split a multi-byte character at the read
            # boundary; they are not evidence against the file.
            header[:-3].decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    return False


def validate_record_file(
    filename: str,
    size: int,
    header: bytes,
    *,
    max_bytes: int = MAX_RECORD_FILE_BYTES,
    allowed_extensions: Collection[str] | None = None,
) -> ValidatedRecordFile:
    """The stored name/type/kind for an upload, or a refusal naming the rules.

    `header` is the file's first bytes (at least 16, or the whole file when
    smaller); `size` its full length. The declared content type is never
    consulted, and size/type are refused before any byte lands.
    """
    name = PurePosixPath(filename.replace("\\", "/")).name
    extension = name.rpartition(".")[2].lower() if "." in name else ""
    # Intersection, never union: a caller naming types outside the platform
    # list (a stale stored list, a hand-built call) still cannot admit them.
    allowed = set(RECORD_FILE_TYPES)
    if allowed_extensions is not None:
        allowed &= set(allowed_extensions)
    accepted = ", ".join(sorted(allowed))
    if size < 1 or size > max_bytes:
        raise BadRequestError(
            message=f"Attach a file up to {max_bytes} bytes",
            details={"max_bytes": max_bytes},
        )
    if extension not in allowed or not _magic_ok(extension, header):
        raise BadRequestError(
            message=f"Attach one of: {accepted}",
            details={"accepted_extensions": sorted(allowed)},
        )
    mime_type, kind = RECORD_FILE_TYPES[extension]
    stem = _UNSAFE_STEM.sub("-", name.rpartition(".")[0]).strip(" .-")[:200] or "file"
    return ValidatedRecordFile(filename=f"{stem}.{extension}", mime_type=mime_type, kind=kind)


def _measure(source: IO[bytes]) -> tuple[int, bytes, str]:
    """An upload's length, first bytes and SHA-256, without loading it whole."""
    digest = hashlib.sha256()
    size = 0
    header = b""
    source.seek(0)
    while chunk := source.read(1024 * 1024):
        if not header:
            header = chunk[:8192]
        size += len(chunk)
        digest.update(chunk)
    source.seek(0)
    return size, header, digest.hexdigest()


class RecordFileOperations(Operations):
    """Uploading, reading and discarding one record's file-column files."""

    async def upload_record_file(
        self,
        ctx: AuthContext,
        table_id: UUID,
        record_id: UUID,
        column_id: UUID,
        *,
        filename: str,
        source: IO[bytes],
    ) -> VirtualTableRecordFile:
        """Attach a file to one record's file column, under the record's authority.

        The row is admitted against the storage quota before any byte
        lands, so a quota refusal leaves no orphan object; a failed object
        write rolls the row back with the request. The organization's
        storage lock is therefore held for the write - bounded by the
        50 MiB cap. The cell is not changed here: the caller names the
        returned id in a normal revision-checked record update, so history,
        triggers and conflict handling stay the record write's. An upload
        never named by a cell is discardable and dies with the record.
        """
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        self._ensure_live(table)
        record = await self._file_record(ctx, table, record_id)
        columns = await self._columns(table)
        await self._require_write(ctx, table, columns, record)
        column = self._file_column(columns, column_id)
        policy = await org_file_policy(self.db, ctx.organization_id, column)
        size, header, sha256 = await asyncio.to_thread(_measure, source)
        validated = validate_record_file(
            filename,
            size,
            header,
            max_bytes=policy.max_bytes,
            allowed_extensions=policy.allowed_extensions,
        )
        file_id = uuid4()
        storage_path = (
            f"{record_file_prefix(ctx.organization_id, table.id, record.id)}/"
            f"{file_id}-{validated.filename}"
        )
        expires_at = (
            datetime.now(UTC) + timedelta(days=policy.retention_days)
            if policy.retention_days is not None
            else None
        )
        async with self.db.begin_nested():
            row = await virtual_table_repo.create_record_file(
                self.db,
                file_id=file_id,
                organization_id=ctx.organization_id,
                table_id=table.id,
                record_id=record.id,
                column_id=column.id,
                filename=validated.filename,
                mime_type=validated.mime_type,
                size=size,
                sha256=sha256,
                storage_path=storage_path,
                expires_at=expires_at,
                created_by=ctx.user_id,
            )
            await quotas.enforce_storage(self.db, ctx, table.id)
        # The object is outside the transaction; register its undo before writing.
        spawn_after_rollback(
            self.db, delete_files_best_effort([storage_path]), name="record-file-upload-rollback"
        )
        await get_file_storage().save_stream_at(storage_path, source)
        return row

    async def read_record_file(
        self,
        ctx: AuthContext,
        table_id: UUID,
        record_id: UUID,
        column_id: UUID,
        file_id: UUID,
    ) -> VirtualTableRecordFile:
        """One file, for a caller who may see its record; otherwise a 404.

        Authority is the record's own - table access, row policy and
        grants - rechecked on every read, range requests included, so
        revoking access takes effect at once and an id learned through an
        app binding (read with its owner's access) still refuses a viewer
        without record access. An archived table's files stay readable; an
        expired file is gone even before the sweep removes it.
        """
        table = await self._load_table(ctx, table_id, Perm.TABLES_VIEW)
        record = await self._file_record(ctx, table, record_id)
        columns = await self._columns(table)
        if not await may_view_row(self.db, ctx, table, columns, record.values, record_id=record.id):
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        row = await virtual_table_repo.get_record_file(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
            column_id=column_id,
            file_id=file_id,
        )
        if row is None or (row.expires_at is not None and row.expires_at <= datetime.now(UTC)):
            raise NotFoundError(message="File not found", details={"file_id": file_id})
        return row

    async def discard_record_file(
        self,
        ctx: AuthContext,
        table_id: UUID,
        record_id: UUID,
        column_id: UUID,
        file_id: UUID,
    ) -> None:
        """Delete an unreferenced upload; a file a cell names is retained.

        Removing the id from the cell first (a normal record update) is
        what makes a referenced file discardable, so bytes never vanish
        from under a value that still names them.
        """
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        self._ensure_live(table)
        record = await self._file_record(ctx, table, record_id)
        columns = await self._columns(table)
        await self._require_write(ctx, table, columns, record)
        cell = record.values.get(str(column_id))
        if isinstance(cell, list) and str(file_id) in cell:
            raise BadRequestError(
                message="Remove the file from the record before discarding it",
                details={"file_id": file_id},
            )
        storage_path = await virtual_table_repo.delete_record_file(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
            column_id=column_id,
            file_id=file_id,
        )
        if storage_path is not None:
            from app.worker.tasks.teardown_tasks import queue_external_state_cleanup

            await queue_external_state_cleanup(self.db, [], [], required_paths=[storage_path])

    @staticmethod
    def _file_column(columns: list[ColumnDef], column_id: UUID) -> ColumnDef:
        for column in columns:
            if column.id == column_id and column.type == "file" and not column.archived:
                return column
        raise NotFoundError(message="File column not found", details={"column_id": column_id})

    async def _require_write(
        self,
        ctx: AuthContext,
        table: VirtualTable,
        columns: list[ColumnDef],
        record: VirtualTableRecord,
    ) -> None:
        if await can_write_record(self.db, ctx, table, record.id, columns, record.values):
            return
        if not await may_view_row(self.db, ctx, table, columns, record.values, record_id=record.id):
            raise NotFoundError(message="Record not found", details={"record_id": record.id})
        raise AuthorizationError(
            message="You do not have permission to write this record's files",
            details={"record_id": record.id},
        )

    async def _file_record(
        self, ctx: AuthContext, table: VirtualTable, record_id: UUID
    ) -> VirtualTableRecord:
        record = await virtual_table_repo.get_record(
            self.db,
            record_id,
            table_id=table.id,
            organization_id=ctx.organization_id,
        )
        if record is None:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        return record
