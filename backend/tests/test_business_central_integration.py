"""Business Central drafts: exactly one unposted draft per external key.

The double below stands in for the standard API v2.0 company scope. It
records every call so dry-run and resume behaviour are checked against the
request log, not against the connector's own claims.
"""

import base64
from urllib.parse import unquote
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.core.business_central_credential import BusinessCentralCredential
from app.core.exceptions import AuthorizationError, BadRequestError, ExternalServiceError
from app.services.integrations.business_central import execute
from app.services.integrations.catalog import PRODUCTS

pytestmark = [pytest.mark.anyio, pytest.mark.security]

VENDOR = uuid4()
ACCOUNT = uuid4()
COMPANY = uuid4()


def credential(**changes: object) -> BusinessCentralCredential:
    values: dict[str, object] = {
        "tenant_id": uuid4(),
        "environment": "Sandbox",
        "company_id": COMPANY,
        "client_id": uuid4(),
        "client_secret": SecretStr("synthetic-secret-value"),
    }
    return BusinessCentralCredential(**(values | changes))


class Double:
    """A minimal Business Central company: headers, lines, dimensions, attachments."""

    def __init__(self, company_id: UUID = COMPANY) -> None:
        self.company_id = company_id
        self.headers: list[dict] = []
        self.lines: dict[str, list[dict]] = {}
        self.dimensions: dict[str, list[dict]] = {}
        self.attachments: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.fail_after: str | None = None

    async def __call__(self, method: str, url: str, body: dict | None) -> tuple[int, dict]:
        path = unquote(url.split("/api/v2.0", 1)[1])
        self.calls.append((method, path))
        if self.fail_after and method == "POST" and self.fail_after in path:
            self.fail_after = None
            raise ExternalServiceError(message="simulated crash after the write landed")
        if path.startswith("/companies("):
            rest = path.split(")", 1)[1]
            if not rest:
                return 200, {"id": str(self.company_id)}
            path = rest
        if method == "GET" and path.startswith("/purchaseInvoices?$filter="):
            key = path.rsplit("'", 2)[1]
            return 200, {"value": [h for h in self.headers if h["vendorInvoiceNumber"] == key]}
        if method == "POST" and path == "/purchaseInvoices":
            header = {**(body or {}), "id": str(uuid4()), "number": "PI-001", "status": "Draft"}
            self.headers.append(header)
            self.lines[header["id"]] = []
            return 201, header
        if "/purchaseInvoiceLines" in path and "$expand" not in path and method == "GET":
            draft_id = path.split("purchaseInvoices(")[1].split(")")[0]
            return 200, {"value": self.lines[draft_id]}
        if "/purchaseInvoiceLines" in path and method == "POST":
            draft_id = path.split("purchaseInvoices(")[1].split(")")[0]
            line = {**(body or {}), "id": str(uuid4())}
            self.lines[draft_id].append(line)
            return 201, line
        if "/dimensionSetLines" in path and "$expand" not in path:
            parent = path.split("/dimensionSetLines")[0]
            if method == "GET":
                return 200, {"value": self.dimensions.get(parent, [])}
            entry = {**(body or {}), "id": str(uuid4())}
            self.dimensions.setdefault(parent, []).append(entry)
            return 201, entry
        if path.startswith("/documentAttachments"):
            if method == "GET":
                return 200, {"value": self.attachments}
            content = base64.b64decode((body or {})["attachmentContent"])
            attachment = {
                "id": str(uuid4()),
                "fileName": (body or {})["fileName"],
                "byteSize": len(content),
                "parentId": (body or {})["parentId"],
                "parentType": (body or {})["parentType"],
            }
            self.attachments.append(attachment)
            return 201, attachment
        if method == "GET" and path.startswith("/purchaseInvoices("):
            draft_id = path.split("purchaseInvoices(")[1].split(")")[0]
            header = next(h for h in self.headers if h["id"] == draft_id)
            return 200, {
                **header,
                "purchaseInvoiceLines": self.lines[draft_id],
                "dimensionSetLines": self.dimensions.get(f"/purchaseInvoices({draft_id})", []),
                "documentAttachments": self.attachments,
            }
        if method == "GET":
            return 200, {
                "value": [{"id": str(VENDOR), "number": "V001", "displayName": "Synthetic"}]
            }
        return 404, {}


def payload(**changes: object) -> dict:
    values: dict[str, object] = {
        "external_key": "synthetic:inv-001",
        "vendor_id": str(VENDOR),
        "invoice_date": "2026-12-01",
        "lines": [
            {
                "account_id": str(ACCOUNT),
                "description": "Synthetic line",
                "quantity": 2,
                "unit_cost": 10.5,
            },
            {
                "account_id": str(ACCOUNT),
                "description": "Second line",
                "quantity": 1,
                "unit_cost": 3,
            },
        ],
        "dimensions": [{"code": "DEPT", "value_code": "OPS"}],
        "attachment": {
            "file_name": "invoice.pdf",
            "content_base64": base64.b64encode(b"%PDF-synthetic").decode(),
        },
    }
    return values | changes


async def run(double: Double, body: dict, *, drafting: bool = True, cred=None) -> dict:
    operation = next(
        op for op in PRODUCTS["business_central"].operations if op.id == "create_draft"
    )
    result = await execute(
        cred or credential(),
        operation,
        parameters={},
        query={},
        body=body,
        drafting_enabled=drafting,
        transport=double,
    )
    return result["result"]


async def test_approved_payload_creates_exactly_one_unposted_draft_with_read_back():
    double = Double()
    result = await run(double, payload())
    assert result["status"] == "Draft"
    assert result["state"]["stage"] == "verified"
    assert len(double.headers) == 1
    assert len(double.lines[result["draft_id"]]) == 2
    assert double.attachments[0]["fileName"] == "invoice.pdf"
    assert not any(
        "post" in path.casefold() and "purchaseInvoices" not in path for _, path in double.calls
    )
    assert not any(method == "DELETE" for method, _ in double.calls)


@pytest.mark.parametrize(
    "crash_on",
    ["/purchaseInvoices", "/purchaseInvoiceLines", "/dimensionSetLines", "/documentAttachments"],
)
async def test_kill_and_retry_at_each_stage_resumes_the_same_draft(crash_on: str):
    double = Double()
    double.fail_after = crash_on
    with pytest.raises(ExternalServiceError):
        await run(double, payload())
    result = await run(double, payload())
    assert result["state"]["stage"] == "verified"
    assert len(double.headers) == 1
    assert len(double.lines[result["draft_id"]]) == 2
    assert len(double.attachments) == 1


async def test_rerunning_a_completed_key_returns_the_existing_draft():
    double = Double()
    first = await run(double, payload())
    posts = [call for call in double.calls if call[0] == "POST"]
    second = await run(double, payload(state=first["state"]))
    assert second["draft_id"] == first["draft_id"]
    assert second["resumed"] is True
    assert [call for call in double.calls if call[0] == "POST"] == posts


async def test_dry_run_renders_calls_and_mutates_nothing():
    double = Double()
    result = await run(double, payload(dry_run=True), drafting=False)
    assert result["dry_run"] is True
    assert double.calls == []
    methods = [call["method"] for call in result["calls"]]
    assert methods.count("POST") == 5  # header, two lines, dimension, attachment
    assert "synthetic-secret-value" not in str(result)


async def test_drafting_off_by_default_refuses_before_any_call():
    double = Double()
    with pytest.raises(AuthorizationError, match="Drafting is off"):
        await run(double, payload(), drafting=False)
    assert double.calls == []


async def test_wrong_company_is_refused_before_any_write():
    double = Double(company_id=uuid4())
    with pytest.raises(AuthorizationError, match="not confirmed"):
        await run(double, payload())
    assert double.headers == []
    assert all(method == "GET" for method, _ in double.calls)


async def test_run_input_cannot_override_scope_or_carry_a_secret():
    double = Double()
    with pytest.raises(BadRequestError):
        await run(double, payload(company_id=str(uuid4())))
    assert double.calls == []
    assert "synthetic-secret-value" not in repr(credential())


def test_no_post_approve_delete_or_vendor_write_operation_exists():
    operations = PRODUCTS["business_central"].operations
    assert {op.id for op in operations} == {
        "list_vendors",
        "list_accounts",
        "list_dimensions",
        "list_dimension_values",
        "list_tax_groups",
        "list_currencies",
        "find_draft",
        "read_draft",
        "create_draft",
    }
    assert all(op.method in {"GET", "POST"} for op in operations)
    assert [op.id for op in operations if op.side_effecting] == ["create_draft"]


async def test_reference_fields_are_allowlisted():
    double = Double()
    operation = next(
        op for op in PRODUCTS["business_central"].operations if op.id == "list_vendors"
    )
    result = await execute(
        credential(),
        operation,
        parameters={},
        query={},
        body={"fields": ["id", "number"]},
        transport=double,
    )
    assert result["result"] == [{"id": str(VENDOR), "number": "V001"}]
    with pytest.raises(BadRequestError, match="Choose vendors fields"):
        await execute(
            credential(),
            operation,
            parameters={},
            query={},
            body={"fields": ["bankAccountNumber"]},
            transport=double,
        )


async def test_read_back_mismatch_routes_to_exception_state():
    double = Double()
    await run(double, payload())
    double.headers[0]["status"] = "Open"
    with pytest.raises(ExternalServiceError) as raised:
        await run(double, payload())
    assert raised.value.details["state"]["stage"] == "exception"
    assert len(double.headers) == 1


async def test_connection_settings_bound_lines_attachment_and_reference_reads():
    from app.core.business_central_credential import BusinessCentralSettings

    settings = BusinessCentralSettings(
        max_lines=1,
        max_attachment_bytes=4,
        max_reference_rows=5,
        reference_fields={"list_vendors": ["id", "number"]},
    )
    double = Double()
    operation = next(
        op for op in PRODUCTS["business_central"].operations if op.id == "create_draft"
    )
    with pytest.raises(BadRequestError, match="at most 1 lines"):
        await execute(
            credential(),
            operation,
            parameters={},
            query={},
            body=payload(dry_run=True),
            drafting_enabled=True,
            transport=double,
            settings=settings,
        )
    assert double.calls == []
    vendors = next(op for op in PRODUCTS["business_central"].operations if op.id == "list_vendors")
    with pytest.raises(BadRequestError, match="Choose vendors fields"):
        await execute(
            credential(),
            vendors,
            parameters={},
            query={},
            body={"fields": ["displayName"]},
            transport=double,
            settings=settings,
        )
    with pytest.raises(BadRequestError, match="at most 5 reference rows"):
        await execute(
            credential(),
            vendors,
            parameters={},
            query={},
            body={"top": 6},
            transport=double,
            settings=settings,
        )
    assert double.calls == []
    # Settings can narrow the allowlist, never widen it.
    with pytest.raises(BadRequestError, match="Choose list_vendors fields"):
        await execute(
            credential(),
            vendors,
            parameters={},
            query={},
            body={},
            transport=double,
            settings=BusinessCentralSettings(
                reference_fields={"list_vendors": ["bankAccountNumber"]}
            ),
        )


async def test_read_retries_never_resend_a_write():
    from app.core.business_central_credential import BusinessCentralSettings

    settings = BusinessCentralSettings(read_retries=2)
    calls: list[str] = []

    async def flaky(method: str, url: str, body: dict | None) -> tuple[int, dict]:
        calls.append(method)
        if len(calls) < 3:
            return 503, {}
        return 200, {"value": []}

    vendors = next(op for op in PRODUCTS["business_central"].operations if op.id == "list_vendors")
    result = await execute(
        credential(),
        vendors,
        parameters={},
        query={},
        body={},
        transport=flaky,
        settings=settings,
    )
    assert result == {"result": []}
    assert calls == ["GET", "GET", "GET"]
