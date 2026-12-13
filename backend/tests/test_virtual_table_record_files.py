"""File columns and record-attached binaries (#472): validation and schema rules.

Service/route authority (row policy, grants, cross-org, quota, retention
sweep) is covered by the integration suite against a real database; these
are the pure rules an upload and a cell are held to before any byte lands.
"""

import hashlib
import io
import uuid

import pytest

from app.core.exceptions import BadRequestError
from app.schemas.virtual_table import ColumnDef, ColumnInput
from app.services.virtual_tables.exceptions import InvalidSchemaError
from app.services.virtual_tables.record_files import (
    _measure,
    record_file_prefix,
    validate_record_file,
)
from app.services.virtual_tables.schema import build_columns
from app.services.virtual_tables.types import CellProblem, validate_cell, validate_filter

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
