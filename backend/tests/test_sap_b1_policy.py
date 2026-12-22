"""Offline policy tests for the inert SAP Business One read scaffold.

No network, no credential and no SAP system is touched: the module under
test is pure policy, and these tests pin its refusals.
"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.exceptions import BadRequestError
from app.services.sap_b1_policy import (
    QUERIES,
    SESSION_ACTIONS,
    SapB1ConnectionConfig,
    audit_fields,
    authorize_read,
    authorize_session_action,
)

_FINGERPRINT = "ab" * 32


def _config(**overrides: object) -> SapB1ConnectionConfig:
    values: dict[str, object] = {
        "origin": "https://sap.example.invalid:50000",
        "company_db": "EXAMPLE_COMPANY",
        "certificate_sha256": _FINGERPRINT,
        "vault_secret_id": uuid4(),
    }
    values.update(overrides)
    return SapB1ConnectionConfig.model_validate(values)


def test_config_is_disabled_by_default_and_holds_only_a_secret_reference() -> None:
    config = _config()
    assert config.enabled is False
    assert config.origin == "https://sap.example.invalid:50000"
    dumped = config.model_dump(mode="json")
    assert set(dumped) == {
        "origin",
        "company_db",
        "certificate_sha256",
        "vault_secret_id",
        "enabled",
    }


def test_fingerprint_is_normalized() -> None:
    spaced = ":".join(["AB"] * 32)
    assert _config(certificate_sha256=spaced).certificate_sha256 == _FINGERPRINT


@pytest.mark.parametrize(
    "origin",
    [
        "http://sap.example.invalid:50000",
        "https://user:pass@sap.example.invalid",
        "https://sap.example.invalid/b1s/v1",
        "https://sap.example.invalid?x=1",
        "https://sap.example.invalid#frag",
        "https://sap .example.invalid",
        "https://",
    ],
)
def test_origin_must_be_a_bare_https_origin(origin: str) -> None:
    with pytest.raises(ValidationError):
        _config(origin=origin)


@pytest.mark.parametrize("company_db", ["", "has space", "a/b", "-leading"])
def test_company_db_shape(company_db: str) -> None:
    with pytest.raises(ValidationError):
        _config(company_db=company_db)


@pytest.mark.parametrize("fingerprint", ["", "ab" * 31, "zz" * 32])
def test_fingerprint_shape(fingerprint: str) -> None:
    with pytest.raises(ValidationError):
        _config(certificate_sha256=fingerprint)


def test_extra_fields_are_refused_so_no_credential_can_be_stored() -> None:
    with pytest.raises(ValidationError):
        _config(password="not-a-real-secret")


def test_only_the_bounded_count_query_is_allowlisted() -> None:
    assert [query.name for query in QUERIES] == ["business_partners_count"]
    query = QUERIES[0]
    assert query.count_only is True
    assert query.fields == ()
    assert query.max_rows == 1


def test_disabled_config_refuses_every_read() -> None:
    with pytest.raises(BadRequestError):
        authorize_read(_config(), "business_partners_count")


def test_enabled_config_authorizes_the_count_read_as_get() -> None:
    authorized = authorize_read(_config(enabled=True), "business_partners_count")
    assert authorized.method == "GET"
    assert authorized.row_cap == 1
    assert authorized.query.entity == "BusinessPartners"


@pytest.mark.parametrize(
    "query_name",
    ["business_partners", "BusinessPartners", "orders", "../Login", ""],
)
def test_unknown_queries_are_refused(query_name: str) -> None:
    with pytest.raises(BadRequestError):
        authorize_read(_config(enabled=True), query_name)


@pytest.mark.parametrize("requested_rows", [0, -1, 2, 1000])
def test_row_cap_is_hard(requested_rows: int) -> None:
    with pytest.raises(BadRequestError):
        authorize_read(_config(enabled=True), "business_partners_count", requested_rows)


def test_login_and_logout_are_the_only_session_posts() -> None:
    assert SESSION_ACTIONS == ("Login", "Logout")
    assert authorize_session_action("Login") == "Login"
    assert authorize_session_action("Logout") == "Logout"
    for action in ["Orders", "login", "DELETE", ""]:
        with pytest.raises(BadRequestError):
            authorize_session_action(action)


def test_audit_fields_carry_no_host_company_or_secret() -> None:
    fields = audit_fields("business_partners_count", outcome="ok", row_count=1)
    assert fields == {
        "integration": "sap_b1",
        "query": "business_partners_count",
        "outcome": "ok",
        "row_count": 1,
    }
    assert audit_fields("business_partners_count", outcome="refused") == {
        "integration": "sap_b1",
        "query": "business_partners_count",
        "outcome": "refused",
    }
