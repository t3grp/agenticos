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


async def test_validation_refusals_never_reach_the_transport(monkeypatch):
    from app.core.business_central_credential import BusinessCentralSettings
    from app.services.integrations import business_central
    from app.services.integrations.catalog import Operation, Product

    double = Double()
    vendors = next(op for op in PRODUCTS["business_central"].operations if op.id == "list_vendors")
    with pytest.raises(BadRequestError, match="Unknown reference operation"):
        await execute(
            credential(),
            vendors,
            parameters={},
            query={},
            body={},
            transport=double,
            settings=BusinessCentralSettings(reference_fields={"nope": ["id"]}),
        )
    with pytest.raises(BadRequestError, match="catalog"):
        await execute(
            credential(),
            vendors,
            parameters={"company": "other"},
            query={},
            body={},
            transport=double,
        )
    # A catalogued id this module does not implement falls through to refusal.
    mystery = Operation("mystery", "Mystery.", "GET", "businesscentral://mystery", ())
    monkeypatch.setattr(
        business_central,
        "PRODUCTS",
        {"business_central": Product("business_central", "BC", "business_central", (mystery,))},
    )
    with pytest.raises(BadRequestError, match="catalog"):
        await execute(credential(), mystery, parameters={}, query={}, body={}, transport=double)
    monkeypatch.undo()

    bad_bodies = [
        payload(lines=[{"description": "x", "quantity": 1, "unit_cost": 1}]),
        payload(lines=[{"line_type": "Item", "description": "x", "quantity": 1, "unit_cost": 1}]),
        payload(
            state={"external_key": "other:key", "stage": "planned"},
        ),
        payload(dimensions=[{"code": "DEPT", "value_code": "OPS", "line_index": 9}]),
    ]
    for body in bad_bodies:
        with pytest.raises(BadRequestError, match="documented"):
            await run(double, body)
    with pytest.raises(BadRequestError, match="not valid base64"):
        await run(
            double,
            payload(attachment={"file_name": "x.pdf", "content_base64": "!!!!"}),
        )
    assert double.calls == []


async def test_optional_header_and_item_line_fields_and_no_attachment():
    body = payload(
        posting_date="2026-12-02",
        due_date="2027-01-01",
        currency_code="SGD",
        lines=[
            {
                "line_type": "Item",
                "item_id": str(ACCOUNT),
                "description": "Widget",
                "quantity": 1,
                "unit_cost": 5,
                "tax_code": "GST",
                "unit_of_measure_code": "EA",
            }
        ],
        dimensions=[{"code": "DEPT", "value_code": "OPS", "line_index": 0}],
        attachment=None,
    )

    class LineDimensionDouble(Double):
        """The base double only routes header dimensions; line ones land here."""

        async def __call__(self, method: str, url: str, body: dict | None) -> tuple[int, dict]:
            if "purchaseInvoiceLines(" in url and "dimensionSetLines" in url:
                if method == "GET":
                    return 200, {"value": self.dimensions.get("line", [])}
                entry = {**(body or {}), "id": str(uuid4())}
                self.dimensions.setdefault("line", []).append(entry)
                return 201, entry
            return await super().__call__(method, url, body)

    double = LineDimensionDouble()
    dry = await run(double, {**body, "dry_run": True}, drafting=False)
    header_call = next(call for call in dry["calls"] if call["url"].endswith("/purchaseInvoices"))
    assert header_call["body"]["postingDate"] == "2026-12-02"
    assert header_call["body"]["dueDate"] == "2027-01-01"
    assert header_call["body"]["currencyCode"] == "SGD"
    line_call = next(call for call in dry["calls"] if "purchaseInvoiceLines" in call["url"])
    assert line_call["body"]["itemId"] == str(ACCOUNT)
    assert line_call["body"]["taxCode"] == "GST"
    assert line_call["body"]["unitOfMeasureCode"] == "EA"
    assert not any("documentAttachments" in call["url"] for call in dry["calls"] if "body" in call)

    result = await run(double, body)
    assert result["state"]["stage"] == "verified"
    assert result["state"]["attachment_id"] is None
    assert not any("documentAttachments?$" in path for _, path in double.calls)


async def test_find_read_and_identify():
    from app.services.integrations.business_central import identify

    double = Double()
    created = await run(double, payload())
    operations = {op.id: op for op in PRODUCTS["business_central"].operations}
    found = await execute(
        credential(),
        operations["find_draft"],
        parameters={},
        query={},
        body={"vendor_id": str(VENDOR), "external_key": "synthetic:inv-001"},
        transport=double,
    )
    assert found["result"][0]["draft_id"] == created["draft_id"]
    assert found["result"][0]["status"] == "Draft"
    read = await execute(
        credential(),
        operations["read_draft"],
        parameters={},
        query={},
        body={"draft_id": created["draft_id"]},
        transport=double,
    )
    assert read["result"]["number"] == "PI-001"
    await identify(credential(), transport=double)
    with pytest.raises(AuthorizationError, match="not confirmed"):
        await identify(credential(), transport=Double(company_id=uuid4()))


async def test_read_exception_retries_refusal_and_defensive_unreachable():
    from app.core.business_central_credential import BusinessCentralSettings

    vendors = next(op for op in PRODUCTS["business_central"].operations if op.id == "list_vendors")
    attempts = 0

    async def flaky(method: str, url: str, body: dict | None) -> tuple[int, dict]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ExternalServiceError(message="transient")
        return 200, {"value": []}

    result = await execute(
        credential(),
        vendors,
        parameters={},
        query={},
        body={},
        transport=flaky,
        settings=BusinessCentralSettings(read_retries=1),
    )
    assert result == {"result": []} and attempts == 2

    async def refused(method: str, url: str, body: dict | None) -> tuple[int, dict]:
        return 403, {}

    with pytest.raises(ExternalServiceError) as caught:
        await execute(credential(), vendors, parameters={}, query={}, body={}, transport=refused)
    assert (caught.value.details or {})["status"] == 403

    # Settings validation forbids a negative retry count; the loop's
    # unreachable guard is what a bypassed model would meet.
    bypassed = BusinessCentralSettings().model_copy(update={"read_retries": -1})
    with pytest.raises(AssertionError):
        await execute(
            credential(),
            vendors,
            parameters={},
            query={},
            body={},
            transport=refused,
            settings=bypassed,
        )


async def test_dimension_and_attachment_limits():
    from app.core.business_central_credential import BusinessCentralSettings

    double = Double()
    operation = next(
        op for op in PRODUCTS["business_central"].operations if op.id == "create_draft"
    )
    for settings, match in (
        (BusinessCentralSettings(max_dimensions=0), "at most 0 dimensions"),
        (BusinessCentralSettings(max_attachment_bytes=4), "attachments up to 4 bytes"),
    ):
        with pytest.raises(BadRequestError, match=match):
            await execute(
                credential(),
                operation,
                parameters={},
                query={},
                body=payload(),
                drafting_enabled=True,
                transport=double,
                settings=settings,
            )
    assert double.calls == []


async def _exception_detail(double: Double, body: dict) -> str:
    with pytest.raises(ExternalServiceError) as caught:
        await run(double, body)
    state = (caught.value.details or {})["state"]
    assert state["stage"] == "exception"
    return state["detail"]


async def test_reconciliation_conflicts_route_to_exception_state():
    # Duplicate external key.
    double = Double()
    await run(double, payload())
    double.headers.append(dict(double.headers[0]))
    assert "more than one" in await _exception_detail(double, payload())

    # Saved state names a different draft than the key finds.
    double = Double()
    await run(double, payload())
    state = {"external_key": "synthetic:inv-001", "stage": "header", "draft_id": str(uuid4())}
    assert "different draft" in await _exception_detail(double, payload(state=state))

    # Saved state names a draft the key cannot find.
    assert "cannot find" in await _exception_detail(Double(), payload(state=state))

    # Header created without an id.
    async def no_header_id(method: str, url: str, body: dict | None) -> tuple[int, dict]:
        if "/companies(" in url and url.rstrip("/").endswith(")"):
            return 200, {"id": str(COMPANY)}
        if method == "GET":
            return 200, {"value": []}
        return 201, {"number": "PI-002"}

    operation = next(
        op for op in PRODUCTS["business_central"].operations if op.id == "create_draft"
    )
    with pytest.raises(ExternalServiceError, match="without an id"):
        await execute(
            credential(),
            operation,
            parameters={},
            query={},
            body=payload(),
            drafting_enabled=True,
            transport=no_header_id,
        )

    # Line created without an id.
    class NoLineId(Double):
        async def __call__(self, method: str, url: str, body: dict | None) -> tuple[int, dict]:
            if method == "POST" and "purchaseInvoiceLines" in url:
                return 201, {}
            return await super().__call__(method, url, body)

    assert "line was created without an id" in await _exception_detail(NoLineId(), payload())

    # Dimension already carries another value.
    double = Double()
    created = await run(double, payload())
    for entries in double.dimensions.values():
        for entry in entries:
            entry["valueCode"] = "OTHER"
    assert "another value" in await _exception_detail(double, payload())
    assert created["draft_id"] == double.headers[0]["id"]

    # Existing attachment has a different size.
    double = Double()
    await run(double, payload())
    double.attachments[0]["byteSize"] = 999
    assert "different size" in await _exception_detail(double, payload())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("description", "Changed"),
        ("quantity", 99),
        ("unitCost", 99),
        ("accountId", None),
    ],
)
async def test_existing_line_mismatch_routes_to_exception(field: str, value: object):
    double = Double()
    created = await run(double, payload())
    line = double.lines[created["draft_id"]][0]
    line[field] = str(uuid4()) if field == "accountId" else value
    assert "existing lines do not match" in await _exception_detail(double, payload())


async def test_existing_item_line_mismatch_routes_to_exception():
    body = payload(
        lines=[
            {
                "line_type": "Item",
                "item_id": str(ACCOUNT),
                "description": "Widget",
                "quantity": 1,
                "unit_cost": 5,
            }
        ],
        dimensions=[],
        attachment=None,
    )
    double = Double()
    created = await run(double, body)
    double.lines[created["draft_id"]][0]["itemId"] = str(uuid4())
    assert "existing lines do not match" in await _exception_detail(double, body)


@pytest.mark.parametrize(
    "tamper",
    ["vendor", "external_key", "status", "lines", "dimension", "attachment"],
)
async def test_read_back_problems_route_to_exception(tamper: str):
    class Tampering(Double):
        async def __call__(self, method: str, url: str, body: dict | None) -> tuple[int, dict]:
            status, result = await super().__call__(method, url, body)
            if "$expand" in url:
                result = dict(result)
                if tamper == "vendor":
                    result["vendorId"] = str(uuid4())
                elif tamper == "external_key":
                    result["vendorInvoiceNumber"] = "other:key"
                elif tamper == "status":
                    result["status"] = "Open"
                elif tamper == "lines":
                    result["purchaseInvoiceLines"] = []
                elif tamper == "dimension":
                    result["dimensionSetLines"] = []
                else:
                    result["documentAttachments"] = []
            return status, result

    detail = await _exception_detail(Tampering(), payload())
    assert detail.startswith("read-back mismatch")


async def test_live_transport_token_cache_and_failure_shapes(monkeypatch):
    import httpx

    from app.core.business_central_credential import BusinessCentralSettings
    from app.services.integrations import business_central
    from app.services.integrations.business_central import _live_transport

    class Stream:
        def __init__(self, status: int, chunks: list[bytes]) -> None:
            self.status_code = status
            self._chunks = chunks

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def aiter_bytes(self):
            for chunk in self._chunks:
                yield chunk

    class FakeClient:
        token_status = 200
        token_json: dict = {"access_token": "synthetic-access"}
        chunks: list[bytes] = [b'{"value": []}']
        fail_post = False
        fail_stream = False
        posts = 0
        authorizations: list[str] = []

        def __init__(self, **kwargs: object) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, data: dict) -> httpx.Response:
            type(self).posts += 1
            assert data["grant_type"] == "client_credentials"
            assert data["client_secret"] == "synthetic-secret-value"
            if type(self).fail_post:
                raise httpx.ConnectError("down", request=httpx.Request("POST", url))
            return httpx.Response(type(self).token_status, json=type(self).token_json)

        def stream(self, method: str, url: str, json: object, headers: dict) -> Stream:
            type(self).authorizations.append(headers["Authorization"])
            if type(self).fail_stream:
                raise httpx.ConnectError("down", request=httpx.Request(method, url))
            return Stream(200, type(self).chunks)

    monkeypatch.setattr(business_central.httpx, "AsyncClient", FakeClient)
    settings = BusinessCentralSettings(max_response_bytes=10_000)

    def fresh() -> object:
        FakeClient.token_status = 200
        FakeClient.token_json = {"access_token": "synthetic-access"}
        FakeClient.chunks = [b'{"value": []}']
        FakeClient.fail_post = False
        FakeClient.fail_stream = False
        FakeClient.posts = 0
        FakeClient.authorizations = []
        return _live_transport(credential(), settings)

    transport = fresh()
    assert await transport("GET", "https://example.invalid/x", None) == (200, {"value": []})
    assert await transport("GET", "https://example.invalid/y", None) == (200, {"value": []})
    assert FakeClient.posts == 1  # the token is cached across calls
    assert FakeClient.authorizations == ["Bearer synthetic-access"] * 2

    transport = fresh()
    FakeClient.chunks = [b"[1, 2]"]
    assert await transport("GET", "https://example.invalid/x", None) == (200, {"value": [1, 2]})

    transport = fresh()
    FakeClient.chunks = []
    assert await transport("GET", "https://example.invalid/x", None) == (200, {})

    for chunks, match in (([b"not json"], "unreadable"), ([b"x" * 10_001], "too large")):
        transport = fresh()
        FakeClient.chunks = chunks
        with pytest.raises(ExternalServiceError, match=match):
            await transport("GET", "https://example.invalid/x", None)

    transport = fresh()
    FakeClient.token_status = 401
    with pytest.raises(ExternalServiceError, match="sign-in was refused"):
        await transport("GET", "https://example.invalid/x", None)

    transport = fresh()
    FakeClient.token_json = {}
    with pytest.raises(ExternalServiceError, match="no access token"):
        await transport("GET", "https://example.invalid/x", None)

    for flag in ("fail_post", "fail_stream"):
        transport = fresh()
        setattr(FakeClient, flag, True)
        with pytest.raises(ExternalServiceError, match="could not be reached"):
            await transport("GET", "https://example.invalid/x", None)


async def test_integration_service_dispatches_business_central(monkeypatch):
    from types import SimpleNamespace
    from typing import cast

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.business_central_credential import BusinessCentralSettings
    from app.services.integrations import authority, business_central
    from app.services.integrations.service import AccountSelection, IntegrationService

    account = SimpleNamespace(id=uuid4())
    settings = BusinessCentralSettings()
    captured: dict = {}

    async def reviewed(db: object, accounts: list, **kwargs: object) -> None:
        captured["reviewed"] = accounts

    async def fake_execute(cred: object, operation: object, **kwargs: object) -> dict:
        captured.update(kwargs)
        captured["credential"] = cred
        captured["operation_id"] = operation.id  # type: ignore[attr-defined]
        return {"result": []}

    class FakeConnections:
        def __init__(self, db: object) -> None:
            pass

        def integration_business_central_credential(self, acct: object, *, organization_id: object):
            captured["credential_account"] = acct
            return credential(), settings

        @staticmethod
        def integration_writes_enabled(acct: object) -> bool:
            return True

    monkeypatch.setattr(authority, "require_reviewed_accounts", reviewed)
    monkeypatch.setattr(business_central, "execute", fake_execute)
    monkeypatch.setattr("app.services.mcp_connection.McpConnectionService", FakeConnections)
    service = IntegrationService(cast(AsyncSession, object()))

    async def fake_account(product: object, selection: object, **kwargs: object):
        return account

    service.account = fake_account  # type: ignore[method-assign]
    service.check_operation_scopes = lambda *args: None  # type: ignore[method-assign]
    result = await service.run(
        "business_central",
        "list_vendors",
        AccountSelection(),
        organization_id=uuid4(),
        person_id=uuid4(),
        parameters={},
        query={},
        body={},
    )
    assert result == {"result": []}
    assert captured["reviewed"] == [account]
    assert captured["drafting_enabled"] is True
    assert captured["settings"] is settings
    assert captured["operation_id"] == "list_vendors"
