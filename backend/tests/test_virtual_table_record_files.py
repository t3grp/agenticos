"""File columns and record-attached binaries (#472): validation, schema and authority.

The pure rules an upload and a cell are held to before any byte lands, the
operations' authority decisions with the repository faked at its boundary,
and the repository statements' scoping. What a real database enforces -
constraints, cascades, the retention sweep's rows - belongs to the
integration suite.
"""

import hashlib
import io
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.background import drain, start_after_rollback, start_deferred
from app.core.exceptions import AuthorizationError, BadRequestError, NotFoundError
from app.core.permissions import AuthContext
from app.repositories import deployment_settings_repo, organization_repo, virtual_table_repo
from app.schemas.virtual_table import ColumnDef, ColumnInput, RecordFileRead, RecordRead
from app.services.virtual_tables import record_files as files_module
from app.services.virtual_tables.exceptions import InvalidRecordError, InvalidSchemaError
from app.services.virtual_tables.record_files import (
    EffectiveFilePolicy,
    RecordFileOperations,
    _magic_ok,
    _measure,
    org_file_policy,
    record_file_prefix,
    record_file_read,
    record_file_url,
    validate_record_file,
)
from app.services.virtual_tables.records import RecordOperations, _export_cell
from app.services.virtual_tables.schema import build_columns
from app.services.virtual_tables.types import CellProblem, validate_cell, validate_filter

pytestmark = pytest.mark.anyio

PDF = b"%PDF-1.7 hello"
PNG = b"\x89PNG\r\n\x1a\nrest"


def _column(**rest) -> ColumnDef:
    return ColumnDef(id=uuid.uuid4(), label="Source", type="file", **rest)


def test_pdf_and_scan_are_accepted_by_magic_bytes():
    assert validate_record_file("Invoice.PDF", len(PDF), PDF).mime_type == "application/pdf"
    assert validate_record_file("scan.png", len(PNG), PNG).kind == "image"


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("page.html", b"<html>hi"),
        ("icon.svg", b"<svg/>"),
        ("invoice.pdf", b"<html>not a pdf"),
        ("scan.png", b"not a png at all"),
        ("no-extension", PDF),
    ],
)
def test_active_and_lying_types_are_refused(filename, data):
    with pytest.raises(BadRequestError):
        validate_record_file(filename, len(data), data)


def test_oversized_is_refused_before_bytes_land():
    with pytest.raises(BadRequestError) as refused:
        validate_record_file("invoice.pdf", 2048, PDF, max_bytes=1024)
    assert refused.value.details == {"max_bytes": 1024}


def test_measure_hashes_exact_bytes():
    size, header, sha256 = _measure(io.BytesIO(PDF))
    assert size == len(PDF)
    assert header == PDF
    assert sha256 == hashlib.sha256(PDF).hexdigest()


def test_prefix_scopes_by_org_table_record():
    org, table, record = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert record_file_prefix(org) == f"table-attachments/{org}"
    assert record_file_prefix(org, table, record) == f"table-attachments/{org}/{table}/{record}"


def test_file_cell_holds_ids_up_to_the_limit():
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    assert validate_cell(_column(file_limit=1), [one]) == [one]
    with pytest.raises(CellProblem):
        validate_cell(_column(file_limit=1), [one, two])
    with pytest.raises(CellProblem):
        validate_cell(_column(), [one, one])
    with pytest.raises(CellProblem):
        validate_cell(_column(), ["not-a-uuid"])
    with pytest.raises(CellProblem, match="Expected a list of file ids"):
        validate_cell(_column(), one)


def test_file_filter_is_contains_or_empty():
    file_id = str(uuid.uuid4())
    assert validate_filter(_column(), "contains", file_id) == file_id
    assert validate_filter(_column(), "is_null", True) is True
    with pytest.raises(CellProblem):
        validate_filter(_column(), "eq", file_id)


def test_file_column_cannot_be_required_or_have_a_default():
    with pytest.raises(InvalidSchemaError):
        build_columns([ColumnInput(label="Source", type="file", nullable=False)], [])
    with pytest.raises(InvalidSchemaError):
        build_columns([ColumnInput(label="Source", type="file", default=[])], [])


def test_file_limits_belong_to_file_columns_only():
    with pytest.raises(InvalidSchemaError):
        build_columns([ColumnInput(label="Name", type="text", file_limit=1)], [])
    columns = build_columns(
        [
            ColumnInput(
                label="Source",
                type="file",
                file_limit=1,
                file_max_bytes=1024,
                file_retention_days=30,
            )
        ],
        [],
    )
    assert columns[0].file_limit == 1
    assert columns[0].file_retention_days == 30


def test_effective_policy_is_the_smallest_of_column_org_and_platform():
    from app.services.virtual_tables.record_files import effective_file_policy

    column = _column(
        file_limit=50,
        file_max_bytes=40 * 1024 * 1024,
        file_retention_days=365,
        file_allowed_extensions=["pdf", "png", "zip"],
    )
    policy = effective_file_policy(
        column,
        org_max_bytes=10 * 1024 * 1024,
        org_max_per_cell=3,
        org_allowed_extensions=["pdf", "docx"],
        org_retention_days=30,
    )
    assert policy.max_bytes == 10 * 1024 * 1024
    assert policy.max_per_cell == 3
    assert policy.retention_days == 30
    assert policy.allowed_extensions == frozenset({"pdf"})

    # Unset column reads as its default; an org cap above it changes nothing,
    # and no stated retention at either layer keeps the file with the record.
    policy = effective_file_policy(_column(), org_max_per_cell=50, org_retention_days=None)
    assert policy.max_per_cell == 10
    assert policy.max_bytes == 50 * 1024 * 1024
    assert policy.retention_days is None

    # Org retention alone states a period; the platform ceiling caps a long one.
    assert effective_file_policy(_column(), org_retention_days=90).retention_days == 90
    assert effective_file_policy(_column(), org_retention_days=9999).retention_days == 3650


def test_allowed_types_only_narrow_and_script_types_stay_refused():
    # A column cannot configure HTML/SVG in, whatever it asks for.
    with pytest.raises(ValueError):
        ColumnInput(label="Source", type="file", file_allowed_extensions=["html"])
    with pytest.raises(ValueError):
        ColumnInput(label="Source", type="file", file_allowed_extensions=[])
    column = ColumnInput(
        label="Source", type="file", file_allowed_extensions=[".PDF", "pdf", "PNG"]
    )
    assert column.file_allowed_extensions == ["pdf", "png"]
    # Even a hand-built allowed set cannot admit a script type at upload.
    with pytest.raises(BadRequestError):
        validate_record_file("page.html", 9, b"<html>hi", allowed_extensions={"html", "pdf"})
    with pytest.raises(BadRequestError) as refused:
        validate_record_file("scan.png", len(PNG), PNG, allowed_extensions={"pdf"})
    assert refused.value.details == {"accepted_extensions": ["pdf"]}


def test_file_parameters_clear_on_explicit_null_and_preserve_when_omitted():
    built = build_columns(
        [
            ColumnInput(
                label="Source",
                type="file",
                file_limit=1,
                file_max_bytes=1024,
                file_retention_days=30,
                file_allowed_extensions=["pdf"],
            )
        ],
        [],
    )
    omitted = build_columns([ColumnInput(id=built[0].id, label="Source", type="file")], built)
    assert omitted[0].file_limit == 1
    assert omitted[0].file_allowed_extensions == ["pdf"]
    cleared = build_columns(
        [
            ColumnInput(
                id=built[0].id,
                label="Source",
                type="file",
                file_limit=None,
                file_max_bytes=None,
                file_retention_days=None,
                file_allowed_extensions=None,
            )
        ],
        built,
    )
    assert cleared[0].file_limit is None
    assert cleared[0].file_max_bytes is None
    assert cleared[0].file_retention_days is None
    assert cleared[0].file_allowed_extensions is None
    with pytest.raises(InvalidSchemaError):
        build_columns([ColumnInput(label="Name", type="text", file_allowed_extensions=["pdf"])], [])


# -- every admitted type is decided by its magic bytes ------------------------

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"
_ZIP = b"PK\x03\x04rest"


@pytest.mark.parametrize(
    ("filename", "data", "mime_type", "kind"),
    [
        ("scan.jpg", b"\xff\xd8\xff\xe0rest", "image/jpeg", "image"),
        ("scan.jpeg", b"\xff\xd8\xff\xe0rest", "image/jpeg", "image"),
        ("scan.gif", b"GIF89arest", "image/gif", "image"),
        ("scan.webp", b"RIFF\x04\x00\x00\x00WEBPrest", "image/webp", "image"),
        ("clip.mp4", b"\x00\x00\x00\x18ftypmp42rest", "video/mp4", "video"),
        ("clip.webm", b"\x1a\x45\xdf\xa3rest", "video/webm", "video"),
        ("song.mp3", b"ID3\x03\x00rest", "audio/mpeg", "audio"),
        ("song.mp3", b"\xff\xfbrest", "audio/mpeg", "audio"),
        ("song.wav", b"RIFF\x04\x00\x00\x00WAVErest", "audio/wav", "audio"),
        ("song.m4a", b"\x00\x00\x00\x18ftypM4A rest", "audio/mp4", "audio"),
        ("song.ogg", b"OggSrest", "audio/ogg", "audio"),
        ("notes.txt", b"plain notes\n", "text/plain", "file"),
        ("notes.md", b"# Notes\n", "text/markdown", "file"),
        ("rows.csv", b"a,b\n1,2\n", "text/csv", "file"),
        ("letter.doc", _OLE, "application/msword", "file"),
        ("sheet.xls", _OLE, "application/vnd.ms-excel", "file"),
        ("deck.ppt", _OLE, "application/vnd.ms-powerpoint", "file"),
        ("bundle.zip", _ZIP, "application/zip", "file"),
        (
            "letter.docx",
            _ZIP,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "file",
        ),
        (
            "sheet.xlsx",
            _ZIP,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "file",
        ),
        (
            "deck.pptx",
            _ZIP,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "file",
        ),
        ("letter.odt", _ZIP, "application/vnd.oasis.opendocument.text", "file"),
        ("sheet.ods", _ZIP, "application/vnd.oasis.opendocument.spreadsheet", "file"),
        ("deck.odp", _ZIP, "application/vnd.oasis.opendocument.presentation", "file"),
    ],
)
def test_every_admitted_type_is_recognised_by_its_magic_bytes(filename, data, mime_type, kind):
    validated = validate_record_file(filename, len(data), data)
    assert (validated.mime_type, validated.kind) == (mime_type, kind)
    assert validated.filename == filename


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("clip.mp4", b"ftyp"),
        ("clip.webm", b"not a webm"),
        ("song.mp3", b"not an mp3"),
        ("song.wav", b"RIFF\x04\x00\x00\x00AVI rest"),
        ("song.ogg", b"not an ogg"),
        ("bundle.zip", b"not a zip"),
        ("letter.doc", b"not an ole file"),
        ("notes.txt", b"text with a \x00 byte"),
        ("notes.txt", b"\xff\xff\xff\xff\xff\xff"),
    ],
)
def test_bytes_that_do_not_match_the_extension_are_refused(filename, data):
    with pytest.raises(BadRequestError):
        validate_record_file(filename, len(data), data)


def test_an_extension_outside_the_platform_list_never_matches():
    assert _magic_ok("exe", b"MZrest") is False
    assert _magic_ok("", PDF) is False


def test_the_stored_filename_is_normalised_from_the_validated_type():
    validated = validate_record_file("..\\..\\My Invoice (final).PDF", len(PDF), PDF)
    assert validated.filename == "My Invoice -final.pdf"
    assert validate_record_file(".pdf", len(PDF), PDF).filename == "file.pdf"


def test_measure_reads_a_file_larger_than_one_chunk():
    data = PDF + b"x" * (1024 * 1024)
    source = io.BytesIO(data)
    size, header, sha256 = _measure(source)
    assert size == len(data)
    assert header == data[:8192]
    assert sha256 == hashlib.sha256(data).hexdigest()
    assert source.tell() == 0


def _file_row(**rest) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "id": uuid.uuid4(),
            "organization_id": uuid.uuid4(),
            "table_id": uuid.uuid4(),
            "record_id": uuid.uuid4(),
            "column_id": uuid.uuid4(),
            "filename": "invoice.pdf",
            "mime_type": "application/pdf",
            "size": len(PDF),
            "sha256": hashlib.sha256(PDF).hexdigest(),
            "storage_path": "table-attachments/secret/path.pdf",
            "expires_at": None,
            "created_by": uuid.uuid4(),
            "created_at": datetime(2026, 12, 1, tzinfo=UTC),
            **rest,
        }
    )


def test_a_file_read_names_the_checked_address_and_no_storage_detail():
    row = _file_row()
    read = record_file_read(row, organization_id=row.organization_id)
    assert read.url == (
        f"/api/tables/{row.table_id}/records/{row.record_id}/files/{row.column_id}/"
        f"{row.id}/invoice.pdf?organization_id={row.organization_id}"
    )
    assert read.uploaded_by == row.created_by
    assert "storage_path" not in read.model_dump()
    assert row.storage_path not in read.model_dump_json()
    assert record_file_url(
        organization_id=row.organization_id,
        table_id=row.table_id,
        record_id=row.record_id,
        column_id=row.column_id,
        file_id=row.id,
        filename="renamed.pdf",
    ) == read.url.replace("invoice.pdf", "renamed.pdf")


async def test_org_policy_falls_back_to_the_column_when_the_org_is_gone(monkeypatch):
    get_by_id = AsyncMock(return_value=None)
    settings = AsyncMock()
    monkeypatch.setattr(organization_repo, "get_by_id", get_by_id)
    monkeypatch.setattr(deployment_settings_repo, "get", settings)

    policy = await org_file_policy(MagicMock(), uuid.uuid4(), _column(file_limit=5))

    assert policy.max_per_cell == 5
    assert policy.retention_days is None
    settings.assert_not_awaited()


async def test_org_policy_reads_the_org_caps_and_the_resolved_retention(monkeypatch):
    organization = SimpleNamespace(
        retention_days={"table_files": 90},
        table_file_max_bytes=2048,
        table_file_max_per_cell=3,
        table_file_allowed_extensions=["pdf", "png"],
    )
    settings_row = SimpleNamespace(
        retention_defaults={"table_files": 30},
        retention_max_days={"table_files": 60},
        audit_retention_floor_days=None,
    )
    monkeypatch.setattr(organization_repo, "get_by_id", AsyncMock(return_value=organization))
    monkeypatch.setattr(deployment_settings_repo, "get", AsyncMock(return_value=settings_row))
    column = _column(
        file_limit=10,
        file_max_bytes=4096,
        file_retention_days=365,
        file_allowed_extensions=["pdf", "zip"],
    )

    policy = await org_file_policy(MagicMock(), uuid.uuid4(), column)

    # The deployment ceiling shortens the org's 90 days to 60, which then caps
    # the column's year; every other knob is the smallest layer too.
    assert policy == EffectiveFilePolicy(
        max_bytes=2048,
        max_per_cell=3,
        retention_days=60,
        allowed_extensions=frozenset({"pdf"}),
    )


# -- uploading, reading and discarding under the record's authority -----------


class _Db:
    def __init__(self):
        self.info = {}

    @asynccontextmanager
    async def begin_nested(self):
        yield


def _operations(
    monkeypatch,
    *,
    values: dict | None = None,
    can_write: bool = True,
    may_view: bool = True,
    retention_days: int | None = 30,
) -> SimpleNamespace:
    org, user = uuid.uuid4(), uuid.uuid4()
    column = ColumnDef(id=uuid.uuid4(), label="Source", type="file")
    table = SimpleNamespace(
        id=uuid.uuid4(), organization_id=org, archived_at=None, row_policy=None, schema_version=1
    )
    record = SimpleNamespace(id=uuid.uuid4(), table_id=table.id, values=values or {})
    ctx = AuthContext(user_id=user, organization_id=org, role="member")
    service = RecordFileOperations(_Db())  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_load_table", AsyncMock(return_value=table))
    monkeypatch.setattr(service, "_columns", AsyncMock(return_value=[column]))
    get_record = AsyncMock(return_value=record)
    monkeypatch.setattr(files_module.virtual_table_repo, "get_record", get_record)
    monkeypatch.setattr(files_module.quotas, "lock_storage", AsyncMock())
    enforce = AsyncMock()
    monkeypatch.setattr(files_module.quotas, "enforce_storage", enforce)
    monkeypatch.setattr(files_module, "can_write_record", AsyncMock(return_value=can_write))
    monkeypatch.setattr(files_module, "may_view_row", AsyncMock(return_value=may_view))
    monkeypatch.setattr(
        files_module,
        "org_file_policy",
        AsyncMock(
            return_value=EffectiveFilePolicy(
                max_bytes=1024,
                max_per_cell=2,
                retention_days=retention_days,
                allowed_extensions=frozenset({"pdf"}),
            )
        ),
    )

    async def create(_db, **fields):
        return SimpleNamespace(
            id=fields.pop("file_id"),
            created_at=datetime.now(UTC),
            **fields,
        )

    create_file = AsyncMock(side_effect=create)
    monkeypatch.setattr(files_module.virtual_table_repo, "create_record_file", create_file)
    storage = MagicMock(save_stream_at=AsyncMock(), delete=AsyncMock())
    monkeypatch.setattr(files_module, "get_file_storage", lambda: storage)
    monkeypatch.setattr("app.services.file_storage.get_file_storage", lambda: storage)
    return SimpleNamespace(
        service=service,
        ctx=ctx,
        org=org,
        user=user,
        table=table,
        record=record,
        column=column,
        get_record=get_record,
        create_file=create_file,
        enforce=enforce,
        storage=storage,
    )


async def test_an_upload_is_admitted_before_its_bytes_land(monkeypatch):
    setup = _operations(monkeypatch)
    before = datetime.now(UTC)
    source = io.BytesIO(PDF)

    row = await setup.service.upload_record_file(
        setup.ctx,
        setup.table.id,
        setup.record.id,
        setup.column.id,
        filename="Invoice.PDF",
        source=source,
    )

    assert row.filename == "Invoice.pdf"
    assert row.mime_type == "application/pdf"
    assert row.size == len(PDF)
    assert row.sha256 == hashlib.sha256(PDF).hexdigest()
    assert row.organization_id == setup.org
    assert row.created_by == setup.user
    assert row.storage_path == (
        f"table-attachments/{setup.org}/{setup.table.id}/{setup.record.id}/{row.id}-Invoice.pdf"
    )
    assert before + timedelta(days=30) <= row.expires_at <= datetime.now(UTC) + timedelta(days=30)
    setup.enforce.assert_awaited_once()
    setup.storage.save_stream_at.assert_awaited_once_with(row.storage_path, source)
    start_deferred(setup.service.db)
    await drain()
    setup.storage.delete.assert_not_awaited()


async def test_an_upload_without_a_stated_retention_keeps_with_the_record(monkeypatch):
    setup = _operations(monkeypatch, retention_days=None)

    row = await setup.service.upload_record_file(
        setup.ctx,
        setup.table.id,
        setup.record.id,
        setup.column.id,
        filename="invoice.pdf",
        source=io.BytesIO(PDF),
    )

    assert row.expires_at is None
    start_deferred(setup.service.db)


@pytest.mark.security
@pytest.mark.parametrize("write_fails", [False, True])
async def test_upload_rollback_removes_only_the_reserved_object(monkeypatch, write_fails):
    setup = _operations(monkeypatch)
    if write_fails:
        setup.storage.save_stream_at.side_effect = OSError("write failed")

    async def upload():
        return await setup.service.upload_record_file(
            setup.ctx,
            setup.table.id,
            setup.record.id,
            setup.column.id,
            filename="invoice.pdf",
            source=io.BytesIO(PDF),
        )

    if write_fails:
        with pytest.raises(OSError, match="write failed"):
            await upload()
    else:
        await upload()

    path = setup.create_file.await_args.kwargs["storage_path"]
    setup.storage.delete.assert_not_awaited()
    start_after_rollback(setup.service.db)
    await drain()
    setup.storage.delete.assert_awaited_once_with(path)


@pytest.mark.security
@pytest.mark.parametrize(
    ("can_write", "may_view", "refusal"),
    [(False, True, AuthorizationError), (False, False, NotFoundError)],
    ids=["visible-reader", "hidden-record"],
)
async def test_an_upload_needs_write_on_the_record_itself(
    monkeypatch, can_write, may_view, refusal
):
    setup = _operations(monkeypatch, can_write=can_write, may_view=may_view)

    with pytest.raises(refusal):
        await setup.service.upload_record_file(
            setup.ctx,
            setup.table.id,
            setup.record.id,
            setup.column.id,
            filename="invoice.pdf",
            source=io.BytesIO(PDF),
        )
    setup.create_file.assert_not_awaited()
    setup.storage.save_stream_at.assert_not_awaited()


async def test_an_upload_to_a_missing_record_or_column_is_not_found(monkeypatch):
    setup = _operations(monkeypatch)
    setup.get_record.return_value = None
    with pytest.raises(NotFoundError, match="Record not found"):
        await setup.service.upload_record_file(
            setup.ctx,
            setup.table.id,
            setup.record.id,
            setup.column.id,
            filename="invoice.pdf",
            source=io.BytesIO(PDF),
        )

    setup = _operations(monkeypatch)
    with pytest.raises(NotFoundError, match="File column not found"):
        await setup.service.upload_record_file(
            setup.ctx,
            setup.table.id,
            setup.record.id,
            uuid.uuid4(),
            filename="invoice.pdf",
            source=io.BytesIO(PDF),
        )
    # An archived file column is no longer a column an upload may name.
    setup.column.archived = True
    with pytest.raises(NotFoundError, match="File column not found"):
        await setup.service.upload_record_file(
            setup.ctx,
            setup.table.id,
            setup.record.id,
            setup.column.id,
            filename="invoice.pdf",
            source=io.BytesIO(PDF),
        )


async def test_a_file_is_read_only_for_a_caller_who_may_see_its_record(monkeypatch):
    setup = _operations(monkeypatch)
    row = _file_row(
        organization_id=setup.org,
        table_id=setup.table.id,
        record_id=setup.record.id,
        column_id=setup.column.id,
    )
    get_file = AsyncMock(return_value=row)
    monkeypatch.setattr(files_module.virtual_table_repo, "get_record_file", get_file)

    read = await setup.service.read_record_file(
        setup.ctx, setup.table.id, setup.record.id, setup.column.id, row.id
    )

    assert read is row
    assert get_file.await_args.kwargs == {
        "organization_id": setup.org,
        "table_id": setup.table.id,
        "record_id": setup.record.id,
        "column_id": setup.column.id,
        "file_id": row.id,
    }


@pytest.mark.security
async def test_a_hidden_record_s_file_is_not_found_and_never_looked_up(monkeypatch):
    setup = _operations(monkeypatch, may_view=False)
    get_file = AsyncMock()
    monkeypatch.setattr(files_module.virtual_table_repo, "get_record_file", get_file)

    with pytest.raises(NotFoundError, match="Record not found"):
        await setup.service.read_record_file(
            setup.ctx, setup.table.id, setup.record.id, setup.column.id, uuid.uuid4()
        )
    get_file.assert_not_awaited()


@pytest.mark.parametrize("row", [None, "expired"], ids=["missing", "expired"])
async def test_a_missing_or_expired_file_is_not_found(monkeypatch, row):
    setup = _operations(monkeypatch)
    found = None if row is None else _file_row(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    monkeypatch.setattr(
        files_module.virtual_table_repo, "get_record_file", AsyncMock(return_value=found)
    )

    with pytest.raises(NotFoundError, match="File not found"):
        await setup.service.read_record_file(
            setup.ctx, setup.table.id, setup.record.id, setup.column.id, uuid.uuid4()
        )


async def test_discarding_an_unreferenced_upload_queues_its_bytes_for_cleanup(monkeypatch):
    file_id = uuid.uuid4()
    setup = _operations(monkeypatch, values={})
    delete = AsyncMock(return_value="table-attachments/org/table/record/file.pdf")
    monkeypatch.setattr(files_module.virtual_table_repo, "delete_record_file", delete)
    queue = AsyncMock()
    monkeypatch.setattr("app.worker.tasks.teardown_tasks.queue_external_state_cleanup", queue)

    await setup.service.discard_record_file(
        setup.ctx, setup.table.id, setup.record.id, setup.column.id, file_id
    )

    assert delete.await_args.kwargs == {
        "organization_id": setup.org,
        "table_id": setup.table.id,
        "record_id": setup.record.id,
        "column_id": setup.column.id,
        "file_id": file_id,
    }
    queue.assert_awaited_once_with(
        setup.service.db,
        [],
        [],
        required_paths=["table-attachments/org/table/record/file.pdf"],
    )


async def test_discarding_a_file_no_row_holds_queues_nothing(monkeypatch):
    setup = _operations(monkeypatch, values={"other": "not-a-list"})
    monkeypatch.setattr(
        files_module.virtual_table_repo, "delete_record_file", AsyncMock(return_value=None)
    )
    queue = AsyncMock()
    monkeypatch.setattr("app.worker.tasks.teardown_tasks.queue_external_state_cleanup", queue)

    await setup.service.discard_record_file(
        setup.ctx, setup.table.id, setup.record.id, setup.column.id, uuid.uuid4()
    )

    queue.assert_not_awaited()


async def test_a_file_a_cell_still_names_cannot_be_discarded(monkeypatch):
    file_id = uuid.uuid4()
    column_id = uuid.uuid4()
    setup = _operations(monkeypatch, values={str(column_id): [str(file_id)]})
    delete = AsyncMock()
    monkeypatch.setattr(files_module.virtual_table_repo, "delete_record_file", delete)

    with pytest.raises(BadRequestError, match="Remove the file from the record"):
        await setup.service.discard_record_file(
            setup.ctx, setup.table.id, setup.record.id, column_id, file_id
        )
    delete.assert_not_awaited()


# -- naming files in a cell, and exporting them -------------------------------


def _check_setup(monkeypatch, *, found: set | None = None) -> SimpleNamespace:
    org = uuid.uuid4()
    column = ColumnDef(id=uuid.uuid4(), label="Source", type="file")
    empty = ColumnDef(id=uuid.uuid4(), label="Other files", type="file")
    text = ColumnDef(id=uuid.uuid4(), label="Name", type="text")
    table = SimpleNamespace(id=uuid.uuid4(), organization_id=org)
    ctx = AuthContext(user_id=uuid.uuid4(), organization_id=org, role="member")
    monkeypatch.setattr(
        files_module,
        "org_file_policy",
        AsyncMock(
            return_value=EffectiveFilePolicy(
                max_bytes=1024,
                max_per_cell=2,
                retention_days=None,
                allowed_extensions=frozenset({"pdf"}),
            )
        ),
    )
    existing = AsyncMock(return_value=found or set())
    monkeypatch.setattr(virtual_table_repo, "existing_record_file_ids", existing)
    return SimpleNamespace(
        service=RecordOperations(MagicMock()),
        ctx=ctx,
        org=org,
        table=table,
        column=column,
        columns=[column, empty, text],
        existing=existing,
    )


async def test_a_cell_may_name_only_this_record_s_own_uploads(monkeypatch):
    one, two, record_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    setup = _check_setup(monkeypatch, found={one, two})

    await setup.service._check_files(
        setup.ctx,
        setup.table,
        record_id,
        setup.columns,
        {
            str(setup.column.id): [str(one), str(two)],
            str(setup.columns[1].id): [],
            str(setup.columns[2].id): "not files",
        },
    )

    assert setup.existing.await_args.kwargs == {
        "organization_id": setup.org,
        "table_id": setup.table.id,
        "record_id": record_id,
        "column_id": setup.column.id,
        "file_ids": [one, two],
    }


@pytest.mark.parametrize(
    ("record_id", "ids", "found", "problem"),
    [
        ("record", 3, set(), "A cell holds at most 2 files"),
        (None, 1, set(), "Upload files after creating the record"),
        ("record", 2, "one", "No such file on this record"),
    ],
    ids=["over-the-org-cap", "on-create", "another-record-s-file"],
)
async def test_a_cell_naming_a_file_it_may_not_hold_is_refused(
    monkeypatch, record_id, ids, found, problem
):
    file_ids = [uuid.uuid4() for _ in range(ids)]
    setup = _check_setup(monkeypatch, found={file_ids[0]} if found == "one" else found)

    with pytest.raises(InvalidRecordError, match=problem):
        await setup.service._check_files(
            setup.ctx,
            setup.table,
            uuid.uuid4() if record_id else None,
            setup.columns,
            {str(setup.column.id): [str(file_id) for file_id in file_ids]},
        )
    if problem != "No such file on this record":
        setup.existing.assert_not_awaited()


def test_an_export_names_a_file_cell_by_its_filenames():
    column = _column()
    record = RecordRead(
        id=uuid.uuid4(),
        table_id=uuid.uuid4(),
        schema_version=1,
        values={str(column.id): [str(uuid.uuid4())]},
        revision=1,
        created_at=datetime.now(UTC),
        files={
            str(column.id): [
                RecordFileRead(
                    id=uuid.uuid4(),
                    column_id=column.id,
                    filename="=evil.pdf",
                    mime_type="application/pdf",
                    size=1,
                    sha256="0" * 64,
                    url="/api/tables/x",
                    uploaded_at=datetime.now(UTC),
                ),
                RecordFileRead(
                    id=uuid.uuid4(),
                    column_id=column.id,
                    filename="report.pdf",
                    mime_type="application/pdf",
                    size=1,
                    sha256="0" * 64,
                    url="/api/tables/y",
                    uploaded_at=datetime.now(UTC),
                ),
            ]
        },
    )

    # A filename a spreadsheet would run as a formula is written as text.
    assert _export_cell(column, record) == "'=evil.pdf; report.pdf"
    assert _export_cell(_column(), record) == ""


# -- the repository statements stay inside their scope ------------------------


class _RepoDb:
    """A session stand-in recording statements instead of executing them."""

    def __init__(self, *, scalar_values=(), scalars_values=()):
        self.statements: list = []
        self.added: list = []
        self.deleted: list = []
        self.flushed = 0
        self.refreshed: list = []
        self._scalar_values = list(scalar_values)
        self._scalars_values = list(scalars_values)

    async def scalar(self, statement):
        self.statements.append(statement)
        return self._scalar_values.pop(0)

    async def scalars(self, statement):
        self.statements.append(statement)
        return iter(self._scalars_values.pop(0))

    def add(self, row) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        self.flushed += 1

    async def refresh(self, row) -> None:
        self.refreshed.append(row)
        row.created_at = datetime.now(UTC)

    async def delete(self, row) -> None:
        self.deleted.append(row)


def _sql(db: _RepoDb, index: int = 0) -> str:
    return str(db.statements[index].compile(compile_kwargs={"literal_binds": True}))


async def test_creating_a_record_file_persists_its_authority_row():
    db = _RepoDb()
    file_id, org, table_id, record_id, column_id, user = (uuid.uuid4() for _ in range(6))

    row = await virtual_table_repo.create_record_file(
        db,  # type: ignore[arg-type]
        file_id=file_id,
        organization_id=org,
        table_id=table_id,
        record_id=record_id,
        column_id=column_id,
        filename="invoice.pdf",
        mime_type="application/pdf",
        size=len(PDF),
        sha256=hashlib.sha256(PDF).hexdigest(),
        storage_path="table-attachments/org/table/record/invoice.pdf",
        expires_at=None,
        created_by=user,
    )

    assert db.added == [row]
    assert db.flushed == 1 and db.refreshed == [row]
    assert (row.id, row.organization_id, row.table_id, row.record_id, row.column_id) == (
        file_id,
        org,
        table_id,
        record_id,
        column_id,
    )
    assert row.created_by == user and row.created_at is not None


@pytest.mark.security
async def test_a_record_file_is_resolved_only_inside_its_whole_scope():
    row = _file_row()
    db = _RepoDb(scalar_values=[row])

    found = await virtual_table_repo.get_record_file(
        db,  # type: ignore[arg-type]
        organization_id=row.organization_id,
        table_id=row.table_id,
        record_id=row.record_id,
        column_id=row.column_id,
        file_id=row.id,
    )

    assert found is row
    sql = _sql(db)
    for scope in ("organization_id", "table_id", "record_id", "column_id", "id"):
        assert f"virtual_table_record_files.{scope} =" in sql


async def test_files_for_records_are_read_in_one_scoped_statement():
    rows = [_file_row(), _file_row()]
    db = _RepoDb(scalars_values=[rows])
    org, table_id = uuid.uuid4(), uuid.uuid4()

    found = await virtual_table_repo.record_files_for_records(
        db,  # type: ignore[arg-type]
        organization_id=org,
        table_id=table_id,
        record_ids=[row.record_id for row in rows],
        column_ids=[row.column_id for row in rows],
    )

    assert found == rows
    sql = _sql(db)
    assert "virtual_table_record_files.organization_id =" in sql
    assert "virtual_table_record_files.record_id IN" in sql
    assert "virtual_table_record_files.column_id IN" in sql

    empty = _RepoDb()
    for record_ids, column_ids in (([], [uuid.uuid4()]), ([uuid.uuid4()], [])):
        assert (
            await virtual_table_repo.record_files_for_records(
                empty,  # type: ignore[arg-type]
                organization_id=org,
                table_id=table_id,
                record_ids=record_ids,
                column_ids=column_ids,
            )
            == []
        )
    assert empty.statements == []


@pytest.mark.security
async def test_existing_file_ids_are_this_record_s_unexpired_uploads():
    one, two = uuid.uuid4(), uuid.uuid4()
    db = _RepoDb(scalars_values=[[one]])
    org, table_id, record_id, column_id = (uuid.uuid4() for _ in range(4))

    found = await virtual_table_repo.existing_record_file_ids(
        db,  # type: ignore[arg-type]
        organization_id=org,
        table_id=table_id,
        record_id=record_id,
        column_id=column_id,
        file_ids=[one, two],
    )

    assert found == {one}
    sql = _sql(db)
    for scope in ("organization_id", "table_id", "record_id", "column_id"):
        assert f"virtual_table_record_files.{scope} =" in sql
    assert "expires_at IS NULL" in sql and "expires_at > now()" in sql

    empty = _RepoDb()
    assert (
        await virtual_table_repo.existing_record_file_ids(
            empty,  # type: ignore[arg-type]
            organization_id=org,
            table_id=table_id,
            record_id=record_id,
            column_id=column_id,
            file_ids=[],
        )
        == set()
    )
    assert empty.statements == []


async def test_deleting_a_record_file_returns_its_storage_path():
    row = _file_row()
    db = _RepoDb(scalar_values=[row.storage_path])

    path = await virtual_table_repo.delete_record_file(
        db,  # type: ignore[arg-type]
        organization_id=row.organization_id,
        table_id=row.table_id,
        record_id=row.record_id,
        column_id=row.column_id,
        file_id=row.id,
    )

    assert path == row.storage_path
    assert db.flushed == 1
    sql = _sql(db)
    assert sql.startswith("DELETE FROM virtual_table_record_files")
    assert "RETURNING virtual_table_record_files.storage_path" in sql
    for scope in ("organization_id", "table_id", "record_id", "column_id", "id"):
        assert f"virtual_table_record_files.{scope} =" in sql


async def test_the_retention_batch_removes_rows_and_their_cell_references():
    org = uuid.uuid4()
    kept_id, other_id = uuid.uuid4(), uuid.uuid4()
    column_id = uuid.uuid4()
    rows = [
        _file_row(id=kept_id, organization_id=org, column_id=column_id, storage_path="paths/kept"),
        _file_row(organization_id=org, column_id=column_id, storage_path="paths/only"),
        _file_row(organization_id=org, column_id=column_id, storage_path="paths/gone-record"),
        _file_row(organization_id=org, column_id=None, storage_path="paths/page"),
        _file_row(organization_id=org, column_id=column_id, storage_path="paths/unreferenced"),
    ]
    records = [
        SimpleNamespace(values={str(column_id): [str(kept_id), str(other_id)]}),
        SimpleNamespace(values={str(column_id): [str(rows[1].id)]}),
        None,
        SimpleNamespace(values={str(column_id): [str(other_id)]}),
    ]
    db = _RepoDb(scalar_values=records, scalars_values=[rows])
    cutoff = datetime.now(UTC)

    removed = await virtual_table_repo.delete_expired_record_files(
        db,  # type: ignore[arg-type]
        organization_id=org,
        cutoff=cutoff,
        limit=10,
        created_before=cutoff - timedelta(days=30),
    )

    assert removed == [row.storage_path for row in rows]
    assert db.deleted == rows and db.flushed == 1
    # The cell keeps the file that is not expiring, and loses the key entirely
    # when its only file goes; a page attachment has no cell to rewrite.
    assert records[0].values == {str(column_id): [str(other_id)]}
    assert records[1].values == {}
    assert records[3].values == {str(column_id): [str(other_id)]}
    sql = _sql(db)
    assert "virtual_table_record_files.organization_id =" in sql
    assert "expires_at <=" in sql and "created_at <=" in sql

    empty = _RepoDb(scalars_values=[[]])
    assert (
        await virtual_table_repo.delete_expired_record_files(
            empty,  # type: ignore[arg-type]
            organization_id=org,
            cutoff=cutoff,
            limit=10,
        )
        == []
    )
    assert "created_at <=" not in _sql(empty)
