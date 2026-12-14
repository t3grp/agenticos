"""Business Central standard API v2.0, bounded to unposted purchase-invoice drafts.

Safety shape, by construction:

- The catalogued surface has no post, approve, delete or vendor-write
  operation, and this module builds every URL from the credential's pinned
  tenant/environment/company. Run input cannot name a host, tenant or company.
- Draft creation is idempotent on a deterministic external key carried in
  ``vendorInvoiceNumber`` (the standard API has no external-document field;
  the key is therefore capped at that field's 35 characters). A retry first
  finds the existing draft and reconciles lines, dimensions and attachment
  against it, appending only what is missing. A mismatch, a duplicate, or a
  draft that is no longer ``Draft`` routes to an exception state instead of
  a silent retry.
- The resumable state is returned to the caller on every outcome so a
  workflow can persist it in its tables; server-side reconciliation by
  external key stays authoritative if that state is lost.
- Dry-run renders the exact calls and performs no transport call at all.
- Errors never carry the client secret or the access token.
"""

import base64
import binascii
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator

from app.core.business_central_credential import (
    BusinessCentralCredential,
    BusinessCentralSettings,
)
from app.core.exceptions import AuthorizationError, BadRequestError, ExternalServiceError
from app.services.integrations.catalog import PRODUCTS, Operation

# method, url, json body -> (status, parsed json object)
Transport = Callable[[str, str, "dict[str, JsonValue] | None"], Awaitable[tuple[int, dict]]]

_REFERENCE: dict[str, tuple[str, tuple[str, ...]]] = {
    "list_vendors": ("vendors", ("id", "number", "displayName", "currencyCode", "blocked")),
    "list_accounts": (
        "accounts",
        ("id", "number", "displayName", "category", "subCategory", "blocked", "directPosting"),
    ),
    "list_dimensions": ("dimensions", ("id", "code", "displayName")),
    "list_dimension_values": (
        "dimensionValues",
        ("id", "code", "displayName", "dimensionId", "blocked"),
    ),
    "list_tax_groups": ("taxGroups", ("id", "code", "displayName")),
    "list_currencies": ("currencies", ("id", "code", "displayName")),
}


def validate_settings(settings: BusinessCentralSettings) -> None:
    """Reference fields may only narrow the code-owned allowlist."""
    for operation_id, fields in settings.reference_fields.items():
        if operation_id not in _REFERENCE:
            raise BadRequestError(message=f"Unknown reference operation: {operation_id}")
        allowed = _REFERENCE[operation_id][1]
        if not fields or not set(fields) <= set(allowed):
            raise BadRequestError(
                message=f"Choose {operation_id} fields from: {', '.join(allowed)}"
            )


_EXTERNAL_KEY = Field(
    min_length=1,
    max_length=35,
    pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$",
    description="Deterministic key per source document, stored as vendorInvoiceNumber.",
)


class _Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[str] = Field(default_factory=list, max_length=20)
    top: int | None = Field(default=None, ge=1, le=500)


class _Find(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor_id: UUID
    external_key: str = _EXTERNAL_KEY


class _Read(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: UUID


class _Line(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_type: Literal["Account", "Item", "Resource", "Fixed Asset", "Charge (Item)"] = "Account"
    account_id: UUID | None = None
    item_id: UUID | None = None
    description: str = Field(min_length=1, max_length=100)
    quantity: float = Field(gt=0, le=1_000_000)
    unit_cost: float = Field(ge=0, le=1_000_000_000)
    tax_code: str | None = Field(default=None, max_length=20)
    unit_of_measure_code: str | None = Field(default=None, max_length=10)

    @model_validator(mode="after")
    def _target(self) -> _Line:
        if self.line_type == "Account" and self.account_id is None:
            raise ValueError("An Account line needs account_id")
        if self.line_type == "Item" and self.item_id is None:
            raise ValueError("An Item line needs item_id")
        return self


class _Dimension(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=20)
    value_code: str = Field(min_length=1, max_length=20)
    line_index: int | None = Field(default=None, ge=0, le=499)


class _Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_name: str = Field(min_length=1, max_length=250, pattern=r"^[^/\\]+$")
    content_base64: str = Field(min_length=4, max_length=10_000_000)

    @property
    def content(self) -> bytes:
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except binascii.Error, ValueError:
            raise BadRequestError(message="attachment.content_base64 is not valid base64") from None


class DraftState(BaseModel):
    """Resumable creation state; the workflow persists this in its tables."""

    model_config = ConfigDict(extra="forbid")
    external_key: str = _EXTERNAL_KEY
    stage: Literal[
        "planned", "header", "lines", "dimensions", "attachment", "verified", "exception"
    ]
    draft_id: UUID | None = None
    draft_number: str | None = None
    line_ids: list[UUID] = Field(default_factory=list, max_length=500)
    dimension_keys: list[str] = Field(default_factory=list, max_length=1000)
    attachment_id: UUID | None = None
    detail: str | None = Field(default=None, max_length=500)


class _Create(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_key: str = _EXTERNAL_KEY
    vendor_id: UUID
    invoice_date: date
    posting_date: date | None = None
    due_date: date | None = None
    currency_code: str | None = Field(default=None, max_length=10)
    lines: list[_Line] = Field(min_length=1, max_length=500)
    dimensions: list[_Dimension] = Field(default_factory=list, max_length=1000)
    attachment: _Attachment | None = None
    dry_run: bool = False
    state: DraftState | None = None

    @model_validator(mode="after")
    def _consistent(self) -> _Create:
        if self.state is not None and self.state.external_key != self.external_key:
            raise ValueError("state.external_key must match external_key")
        for dimension in self.dimensions:
            if dimension.line_index is not None and dimension.line_index >= len(self.lines):
                raise ValueError("dimension line_index is outside lines")
        return self


def _odata(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _header_body(payload: _Create) -> dict[str, JsonValue]:
    body: dict[str, JsonValue] = {
        "vendorId": str(payload.vendor_id),
        "vendorInvoiceNumber": payload.external_key,
        "invoiceDate": payload.invoice_date.isoformat(),
    }
    if payload.posting_date:
        body["postingDate"] = payload.posting_date.isoformat()
    if payload.due_date:
        body["dueDate"] = payload.due_date.isoformat()
    if payload.currency_code:
        body["currencyCode"] = payload.currency_code
    return body


def _line_body(line: _Line, sequence: int) -> dict[str, JsonValue]:
    body: dict[str, JsonValue] = {
        "sequence": sequence,
        "lineType": line.line_type,
        "description": line.description,
        "quantity": line.quantity,
        "unitCost": line.unit_cost,
    }
    if line.account_id:
        body["accountId"] = str(line.account_id)
    if line.item_id:
        body["itemId"] = str(line.item_id)
    if line.tax_code:
        body["taxCode"] = line.tax_code
    if line.unit_of_measure_code:
        body["unitOfMeasureCode"] = line.unit_of_measure_code
    return body


def _dimension_body(dimension: _Dimension) -> dict[str, JsonValue]:
    return {"code": dimension.code, "valueCode": dimension.value_code}


def _attachment_body(payload: _Create, draft_id: str) -> dict[str, JsonValue]:
    assert payload.attachment is not None
    return {
        "parentId": draft_id,
        "parentType": "Purchase Invoice",
        "fileName": payload.attachment.file_name,
        "attachmentContent": payload.attachment.content_base64,
    }


def _render_calls(
    credential: BusinessCentralCredential, payload: _Create
) -> list[dict[str, JsonValue]]:
    base = credential.api_base
    draft = "{draftId}"
    calls: list[dict[str, JsonValue]] = [
        {
            "method": "GET",
            "url": f"{base.rsplit('/companies(', 1)[0]}/companies({credential.company_id})",
        },
        {
            "method": "GET",
            "url": (
                f"{base}/purchaseInvoices?$filter=vendorId eq {payload.vendor_id} "
                f"and vendorInvoiceNumber eq {_odata(payload.external_key)}"
            ),
        },
        {"method": "POST", "url": f"{base}/purchaseInvoices", "body": _header_body(payload)},
    ]
    for index, line in enumerate(payload.lines):
        calls.append(
            {
                "method": "POST",
                "url": f"{base}/purchaseInvoices({draft})/purchaseInvoiceLines",
                "body": _line_body(line, index + 1),
            }
        )
    for dimension in payload.dimensions:
        parent = (
            f"purchaseInvoices({draft})"
            if dimension.line_index is None
            else f"purchaseInvoiceLines({{lineId{dimension.line_index}}})"
        )
        calls.append(
            {
                "method": "POST",
                "url": f"{base}/{parent}/dimensionSetLines",
                "body": _dimension_body(dimension),
            }
        )
    if payload.attachment:
        body = _attachment_body(payload, draft)
        body["attachmentContent"] = f"<{len(payload.attachment.content)} bytes, base64>"
        calls.append({"method": "POST", "url": f"{base}/documentAttachments", "body": body})
    calls.append(
        {
            "method": "GET",
            "url": f"{base}/purchaseInvoices({draft})?$expand=purchaseInvoiceLines,dimensionSetLines,documentAttachments",
        }
    )
    return calls


class _Client:
    def __init__(
        self,
        credential: BusinessCentralCredential,
        transport: Transport | None,
        settings: BusinessCentralSettings | None = None,
    ) -> None:
        self.credential = credential
        self.settings = settings or BusinessCentralSettings()
        self._transport = transport or _live_transport(credential, self.settings)
        self.audit: list[dict[str, JsonValue]] = []

    async def _send(
        self, method: str, url: str, body: dict[str, JsonValue] | None, audit_path: str
    ) -> tuple[int, dict]:
        """Retry reads only; a write is resumed by external key, never resent blind."""
        attempts = 1 + (self.settings.read_retries if method == "GET" else 0)
        for attempt in range(attempts):
            try:
                status, result = await self._transport(method, url, body)
            except ExternalServiceError:
                self.audit.append({"method": method, "path": audit_path, "status": 0})
                if attempt + 1 == attempts:
                    raise
                continue
            self.audit.append({"method": method, "path": audit_path, "status": status})
            if status < 500 or attempt + 1 == attempts:
                return status, result
        raise AssertionError("unreachable")

    async def call(self, method: str, path: str, body: dict[str, JsonValue] | None = None) -> dict:
        url = f"{self.credential.api_base}{path}"
        status, result = await self._send(method, url, body, path.split("?")[0])
        if not 200 <= status < 300:
            raise ExternalServiceError(
                message=(
                    "Business Central refused the operation; check the app registration, "
                    "the Entra application permission set in Business Central, and the "
                    "pinned tenant, environment and company"
                ),
                details={"status": status, "method": method},
            )
        return result

    async def verify_company(self) -> None:
        """Refuse a wrong-company scope before any write."""
        base = self.credential.api_base.rsplit("/companies(", 1)[0]
        status, result = await self._send(
            "GET", f"{base}/companies({self.credential.company_id})", None, "/companies"
        )
        if not 200 <= status < 300 or str(result.get("id", "")).casefold() != str(
            self.credential.company_id
        ):
            raise AuthorizationError(
                message="The pinned Business Central company was not confirmed; refusing to write"
            )


def _live_transport(
    credential: BusinessCentralCredential, settings: BusinessCentralSettings
) -> Transport:
    token: str | None = None

    async def transport(
        method: str, url: str, body: dict[str, JsonValue] | None
    ) -> tuple[int, dict]:
        nonlocal token
        try:
            async with httpx.AsyncClient(
                timeout=settings.request_timeout_seconds, follow_redirects=False
            ) as client:
                if token is None:
                    response = await client.post(
                        credential.token_url,
                        data={
                            "grant_type": "client_credentials",
                            "client_id": str(credential.client_id),
                            "client_secret": credential.client_secret.get_secret_value(),
                            "scope": "https://api.businesscentral.dynamics.com/.default",
                        },
                    )
                    if response.status_code != 200:
                        raise ExternalServiceError(
                            message="Business Central sign-in was refused; check the app registration and client secret",
                            details={"status": response.status_code},
                        )
                    token = str(response.json().get("access_token") or "")
                    if not token:
                        raise ExternalServiceError(
                            message="Business Central sign-in returned no access token"
                        )
                async with client.stream(
                    method,
                    url,
                    json=body,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                ) as response:
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > settings.max_response_bytes:
                            raise ExternalServiceError(
                                message="Narrow the Business Central request; the response is too large"
                            )
                    status = response.status_code
        except httpx.HTTPError:
            raise ExternalServiceError(
                message="Business Central could not be reached; a write may already have completed, so retry with the same external key"
            ) from None
        if not content:
            return status, {}
        try:
            parsed = httpx.Response(status, content=bytes(content)).json()
        except ValueError:
            raise ExternalServiceError(
                message="Business Central returned an unreadable response"
            ) from None
        return status, parsed if isinstance(parsed, dict) else {"value": parsed}

    return transport


async def identify(
    credential: BusinessCentralCredential,
    transport: Transport | None = None,
    settings: BusinessCentralSettings | None = None,
) -> None:
    """Confirm the pinned company is reachable before sealing the connection."""
    validate_settings(settings or BusinessCentralSettings())
    await _Client(credential, transport, settings).verify_company()


def _values(result: dict) -> list[dict]:
    value = result.get("value")
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


async def _find(client: _Client, vendor_id: UUID, external_key: str) -> list[dict]:
    filter_ = quote(
        f"vendorId eq {vendor_id} and vendorInvoiceNumber eq {_odata(external_key)}", safe=""
    )
    return _values(await client.call("GET", f"/purchaseInvoices?$filter={filter_}"))


def _exception(state: DraftState, detail: str) -> ExternalServiceError:
    state.stage = "exception"
    state.detail = detail
    return ExternalServiceError(
        message=f"Business Central draft needs review: {detail}",
        details={"state": state.model_dump(mode="json")},
    )


def _close(actual: object, expected: float) -> bool:
    return isinstance(actual, (int, float)) and abs(float(actual) - expected) < 0.005


def _line_matches(existing: dict, line: _Line) -> bool:
    if existing.get("description") != line.description:
        return False
    if not _close(existing.get("quantity"), line.quantity):
        return False
    if not _close(existing.get("unitCost"), line.unit_cost):
        return False
    if line.account_id and str(existing.get("accountId", "")).casefold() != str(line.account_id):
        return False
    return not (line.item_id and str(existing.get("itemId", "")).casefold() != str(line.item_id))


async def _create_draft(
    client: _Client, payload: _Create, *, drafting_enabled: bool
) -> dict[str, JsonValue]:
    state = payload.state or DraftState(external_key=payload.external_key, stage="planned")
    settings = client.settings
    if len(payload.lines) > settings.max_lines:
        raise BadRequestError(
            message=f"This connection allows at most {settings.max_lines} lines per draft"
        )
    if len(payload.dimensions) > settings.max_dimensions:
        raise BadRequestError(
            message=f"This connection allows at most {settings.max_dimensions} dimensions per draft"
        )
    if payload.attachment and len(payload.attachment.content) > settings.max_attachment_bytes:
        raise BadRequestError(
            message=f"This connection allows attachments up to {settings.max_attachment_bytes} bytes"
        )
    if payload.dry_run:
        dry_run_result: dict[str, JsonValue] = {
            "dry_run": True,
            "external_key": payload.external_key,
            "calls": [*_render_calls(client.credential, payload)],
            "state": state.model_dump(mode="json"),
        }
        return dry_run_result
    if not drafting_enabled:
        raise AuthorizationError(
            message="Drafting is off for this Business Central connection; enable write access on the connection to create unposted drafts"
        )
    await client.verify_company()
    found = await _find(client, payload.vendor_id, payload.external_key)
    if len(found) > 1:
        raise _exception(state, "more than one draft carries this external key")
    if found:
        header = found[0]
        draft_id = str(header.get("id") or "")
        if state.draft_id is not None and str(state.draft_id) != draft_id.casefold():
            raise _exception(state, "saved state names a different draft than the external key")
        if header.get("status") not in (None, "Draft"):
            raise _exception(state, f"the existing document is {header.get('status')}, not Draft")
        resumed = True
    else:
        if state.draft_id is not None:
            raise _exception(state, "saved state names a draft the external key cannot find")
        header = await client.call("POST", "/purchaseInvoices", _header_body(payload))
        draft_id = str(header.get("id") or "")
        if not draft_id:
            raise _exception(state, "Business Central created a header without an id")
        resumed = False
    state.draft_id = UUID(draft_id)
    state.draft_number = str(header.get("number") or "") or state.draft_number
    state.stage = "header"

    existing_lines = _values(
        await client.call("GET", f"/purchaseInvoices({draft_id})/purchaseInvoiceLines")
    )
    existing_lines.sort(key=lambda item: item.get("sequence") or 0)
    if len(existing_lines) > len(payload.lines) or any(
        not _line_matches(existing, payload.lines[index])
        for index, existing in enumerate(existing_lines)
    ):
        raise _exception(state, "existing lines do not match the intended payload")
    line_ids = [str(item.get("id") or "") for item in existing_lines]
    for index in range(len(existing_lines), len(payload.lines)):
        created = await client.call(
            "POST",
            f"/purchaseInvoices({draft_id})/purchaseInvoiceLines",
            _line_body(payload.lines[index], index + 1),
        )
        line_ids.append(str(created.get("id") or ""))
    if any(not line_id for line_id in line_ids):
        raise _exception(state, "a line was created without an id")
    state.line_ids = [UUID(line_id) for line_id in line_ids]
    state.stage = "lines"

    dimension_keys: list[str] = []
    for dimension in payload.dimensions:
        parent = (
            f"/purchaseInvoices({draft_id})"
            if dimension.line_index is None
            else f"/purchaseInvoiceLines({line_ids[dimension.line_index]})"
        )
        key = f"{dimension.line_index}:{dimension.code}={dimension.value_code}"
        existing = _values(await client.call("GET", f"{parent}/dimensionSetLines"))
        match = [item for item in existing if item.get("code") == dimension.code]
        if match and match[0].get("valueCode") != dimension.value_code:
            raise _exception(state, f"dimension {dimension.code} already has another value")
        if not match:
            await client.call("POST", f"{parent}/dimensionSetLines", _dimension_body(dimension))
        dimension_keys.append(key)
    state.dimension_keys = dimension_keys
    state.stage = "dimensions"

    if payload.attachment:
        filter_ = quote(f"parentId eq {draft_id} and parentType eq 'Purchase Invoice'", safe="")
        existing = _values(await client.call("GET", f"/documentAttachments?$filter={filter_}"))
        match = [item for item in existing if item.get("fileName") == payload.attachment.file_name]
        if match:
            if match[0].get("byteSize") not in (None, len(payload.attachment.content)):
                raise _exception(state, "the existing attachment has a different size")
            state.attachment_id = UUID(str(match[0].get("id")))
        else:
            created = await client.call(
                "POST", "/documentAttachments", _attachment_body(payload, draft_id)
            )
            state.attachment_id = UUID(str(created.get("id")))
        state.stage = "attachment"

    read_back = await client.call(
        "GET",
        f"/purchaseInvoices({draft_id})?$expand=purchaseInvoiceLines,dimensionSetLines,documentAttachments",
    )
    problems = _read_back_problems(read_back, payload, line_ids)
    if problems:
        raise _exception(state, "read-back mismatch: " + "; ".join(problems))
    state.stage = "verified"
    state.detail = None
    result: dict[str, JsonValue] = {
        "dry_run": False,
        "resumed": resumed,
        "external_key": payload.external_key,
        "draft_id": draft_id,
        "draft_number": state.draft_number,
        "status": "Draft",
        "state": state.model_dump(mode="json"),
        "audit": [*client.audit],
    }
    return result


def _read_back_problems(read_back: dict, payload: _Create, line_ids: list[str]) -> list[str]:
    problems: list[str] = []
    if str(read_back.get("vendorId", "")).casefold() != str(payload.vendor_id):
        problems.append("vendor")
    if read_back.get("vendorInvoiceNumber") != payload.external_key:
        problems.append("external key")
    if read_back.get("status") not in (None, "Draft"):
        problems.append("status is not Draft")
    lines = read_back.get("purchaseInvoiceLines")
    lines = [item for item in lines if isinstance(item, dict)] if isinstance(lines, list) else []
    lines.sort(key=lambda item: item.get("sequence") or 0)
    if len(lines) != len(payload.lines) or any(
        not _line_matches(existing, payload.lines[index]) for index, existing in enumerate(lines)
    ):
        problems.append("lines")
    header_dims = {
        (str(item.get("code")), str(item.get("valueCode")))
        for item in read_back.get("dimensionSetLines") or []
        if isinstance(item, dict)
    }
    for dimension in payload.dimensions:
        if (
            dimension.line_index is None
            and (dimension.code, dimension.value_code) not in header_dims
        ):
            problems.append(f"dimension {dimension.code}")
    if payload.attachment:
        attachments = [
            item for item in read_back.get("documentAttachments") or [] if isinstance(item, dict)
        ]
        if not any(item.get("fileName") == payload.attachment.file_name for item in attachments):
            problems.append("attachment")
    return problems


async def execute(
    credential: BusinessCentralCredential,
    operation: Operation,
    *,
    parameters: dict[str, str],
    query: dict[str, str],
    body: dict[str, JsonValue] | None,
    drafting_enabled: bool = False,
    transport: Transport | None = None,
    settings: BusinessCentralSettings | None = None,
) -> dict[str, JsonValue]:
    """Run one catalogued operation; no other Business Central call is reachable."""
    if (
        parameters
        or query
        or operation
        not in tuple(
            op
            for product in PRODUCTS.values()
            if product.provider == "business_central"
            for op in product.operations
        )
    ):
        raise BadRequestError(message="Use an operation from the Business Central catalog")
    validate_settings(settings or BusinessCentralSettings())
    client = _Client(credential, transport, settings)
    try:
        if operation.id in _REFERENCE:
            request = _Reference.model_validate(body or {})
            entity, platform_allowed = _REFERENCE[operation.id]
            allowed = tuple(client.settings.reference_fields.get(operation.id, platform_allowed))
            fields = request.fields or list(allowed)
            if not set(fields) <= set(allowed):
                raise BadRequestError(message=f"Choose {entity} fields from: {', '.join(allowed)}")
            top = request.top or client.settings.reference_top
            if top > client.settings.max_reference_rows:
                raise BadRequestError(
                    message=f"This connection allows at most {client.settings.max_reference_rows} reference rows"
                )
            select = quote(",".join(fields), safe=",")
            result = await client.call("GET", f"/{entity}?$select={select}&$top={top}")
            return {
                "result": [{field: item.get(field) for field in fields} for item in _values(result)]
            }
        if operation.id == "find_draft":
            request = _Find.model_validate(body or {})
            found = await _find(client, request.vendor_id, request.external_key)
            return {
                "result": [
                    {
                        "draft_id": item.get("id"),
                        "draft_number": item.get("number"),
                        "status": item.get("status"),
                        "vendor_id": item.get("vendorId"),
                        "external_key": item.get("vendorInvoiceNumber"),
                    }
                    for item in found
                ]
            }
        if operation.id == "read_draft":
            request = _Read.model_validate(body or {})
            result = await client.call(
                "GET",
                f"/purchaseInvoices({request.draft_id})?$expand=purchaseInvoiceLines,dimensionSetLines,documentAttachments",
            )
            return {"result": result}
        if operation.id == "create_draft":
            payload = _Create.model_validate(body or {})
            return {
                "result": await _create_draft(client, payload, drafting_enabled=drafting_enabled)
            }
    except ValidationError:
        raise BadRequestError(
            message="Use the body documented by this Business Central operation"
        ) from None
    raise BadRequestError(message="Use an operation from the Business Central catalog")
