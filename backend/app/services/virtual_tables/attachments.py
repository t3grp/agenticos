"""Video/file attachments on a record's page body (#388 slice 3).

Bytes live in general file storage under a deterministic prefix -
``table-attachments/{organization}/{table}/{record}/...`` - so record
delete, table purge and organization purge each queue one prefix delete in
the durable cleanup job, and no enumeration of paths can miss an object.
The metadata row (`VirtualTableBodyAttachment`) is the authority record;
this module only decides what may be stored and where.

Types are an allowlist decided by extension *and* magic bytes, never by
the declared content type: what is served inline (video, audio, PDF) must
be what its name claims, and script-bearing types (HTML, SVG, JS, CSS,
XML) are refused outright rather than merely forced to download. The
stored filename's extension is server-normalized from the validated type,
because the serving layer decides inline vs attachment by suffix.
"""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal
from uuid import UUID

from app.core.exceptions import BadRequestError

MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024
"""The issue's suggested cap; the body-size middleware already admits it."""

AttachmentKind = Literal["video", "audio", "file"]

# Extension -> (canonical mime, kind). Images are absent on purpose: they
# keep the 5 MiB table-media path with its own read rules.
ATTACHMENT_TYPES: dict[str, tuple[str, AttachmentKind]] = {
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

_ZIP_CONTAINER = frozenset({"zip", "docx", "xlsx", "pptx", "odt", "ods", "odp"})
_OLE_CONTAINER = frozenset({"doc", "xls", "ppt"})
_TEXT = frozenset({"txt", "md", "csv"})

_UNSAFE_STEM = re.compile(r"[^\w.\- ]+", re.UNICODE)


@dataclass(frozen=True)
class ValidatedAttachment:
    filename: str
    mime_type: str
    kind: AttachmentKind


def attachment_prefix(
    organization_id: UUID, table_id: UUID | None = None, record_id: UUID | None = None
) -> str:
    """The storage prefix one scope's attachment bytes live under."""
    prefix = f"table-attachments/{organization_id}"
    if table_id is not None:
        prefix = f"{prefix}/{table_id}"
    if record_id is not None:
        prefix = f"{prefix}/{record_id}"
    return prefix


def attachment_url(
    *,
    organization_id: UUID,
    table_id: UUID,
    record_id: UUID,
    attachment_id: UUID,
    filename: str,
) -> str:
    """Where the console reads an attachment; a media element cannot send headers.

    The filename leaf names the download and carries the validated
    extension the renderer and serving layer type it by.
    """
    return (
        f"/api/tables/{table_id}/records/{record_id}/body/attachments/"
        f"{attachment_id}/{filename}?organization_id={organization_id}"
    )


def _magic_ok(extension: str, header: bytes) -> bool:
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


def validate_attachment(filename: str, size: int, header: bytes) -> ValidatedAttachment:
    """The stored name/type/kind for an upload, or a refusal naming the rules.

    `header` is the file's first bytes (at least 16, or the whole file when
    smaller); `size` its full length. The declared content type is never
    consulted.
    """
    name = PurePosixPath(filename.replace("\\", "/")).name
    extension = name.rpartition(".")[2].lower() if "." in name else ""
    accepted = ", ".join(sorted(ATTACHMENT_TYPES))
    if size < 1 or size > MAX_ATTACHMENT_BYTES:
        raise BadRequestError(
            message="Attach a file up to 50 MiB",
            details={"max_bytes": MAX_ATTACHMENT_BYTES},
        )
    if extension not in ATTACHMENT_TYPES or not _magic_ok(extension, header):
        raise BadRequestError(
            message=f"Attach one of: {accepted}",
            details={"accepted_extensions": sorted(ATTACHMENT_TYPES)},
        )
    mime_type, kind = ATTACHMENT_TYPES[extension]
    stem = _UNSAFE_STEM.sub("-", name.rpartition(".")[0]).strip(" .-")[:200] or "file"
    return ValidatedAttachment(
        filename=f"{stem}.{extension}", mime_type=mime_type, kind=kind
    )
