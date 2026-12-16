"""The #130 receipt records bounded live evidence without secrets or values."""

import copy
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from app.db.models.coding_account import CodingAccount
from app.services.coding_account_usage._service import supported

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "coding_pool_acceptance_receipt", ROOT / "scripts/coding_pool_acceptance_receipt.py"
)
assert spec is not None and spec.loader is not None
receipt_tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt_tool)


def valid_receipt() -> dict:  # hand-recorded JSON shape
    return {
        "schema_version": 1,
        "issue": 130,
        "adapter": "codex_openai_codex",
        "environment": "staging",
        "recorded_at": "2026-12-12T10:00:00+08:00",
        "release": "1.120.0-t3.1",
        "codex_runtime_version": "0.160.0",
        "owner_approval": True,
        "account_count": 2,
        "request_count": 2,
        "accounts": [
            {
                "pool_member": True,
                "snapshot": {
                    "status": "available",
                    "source": "native_runtime",
                    "reason_code": None,
                    "fields_observed": [
                        "status",
                        "observed_at",
                        "valid_until",
                        "source",
                        "windows",
                    ],
                    "windows": [
                        {
                            "name": "primary",
                            "unit": "percent",
                            "used_present": True,
                            "resets_at_present": True,
                            "window_duration_present": True,
                        }
                    ],
                    "model_catalog_status": "advertised",
                },
            },
            {
                "pool_member": True,
                "snapshot": {
                    "status": "unknown",
                    "source": "unavailable",
                    "reason_code": "telemetry_unavailable",
                    "fields_observed": ["status", "source", "reason_code"],
                    "windows": [],
                    "model_catalog_status": "unknown",
                },
            },
        ],
    }


def test_a_bounded_redacted_receipt_validates_and_renders() -> None:
    receipt = valid_receipt()

    assert receipt_tool.validate(receipt) == []
    rendered = receipt_tool.render_markdown(receipt)
    assert "Accounts: 2; bounded refresh requests: 2" in rendered
    assert "primary (percent, used present" in rendered
    assert "No credentials" in rendered


def test_the_blank_template_is_not_itself_a_receipt() -> None:
    errors = receipt_tool.validate(receipt_tool.template())

    assert any("owner_approval" in error for error in errors)
    assert any("recorded_at" in error for error in errors)


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (lambda r: r.update(request_count=3), "one bounded refresh per pooled account"),
        (lambda r: r.update(account_count=11, request_count=11), "between 1 and 10"),
        (lambda r: r.update(owner_approval=False), "owner must approve"),
        (lambda r: r["accounts"].pop(), "one entry per counted account"),
        (lambda r: r["accounts"][0].update(pool_member=False), "pooled accounts only"),
        (lambda r: r["accounts"][0]["snapshot"].update(windows=[]), "reported window"),
        (lambda r: r["accounts"][1]["snapshot"].update(reason_code=None), "must say why"),
        (
            lambda r: r["accounts"][0]["snapshot"].update(fields_observed=["status", "account_id"]),
            "only",
        ),
        (lambda r: r.update(environment="https://example.invalid"), "environment"),
    ],
)
def test_unbounded_or_incomplete_receipts_are_refused(
    mutate: Callable[[dict], object], fragment: str
) -> None:
    receipt = valid_receipt()
    mutate(receipt)

    assert any(fragment in error for error in receipt_tool.validate(receipt))


@pytest.mark.security
def test_secret_like_values_are_refused_without_being_echoed() -> None:
    receipt = valid_receipt()
    receipt["accounts"][0]["snapshot"]["windows"][0]["name"] = "owner@example.invalid"
    receipt["note"] = "sk-notarealsecretvalue"

    errors = receipt_tool.validate(receipt)

    assert any("unknown keys" in error for error in errors)
    assert any("looks like an identifier or secret" in error for error in errors)
    assert all("example.invalid" not in error and "sk-" not in error for error in errors)


def test_cli_renders_markdown_and_refuses_invalid_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(valid_receipt()))

    assert receipt_tool.main([str(path)]) == 0
    assert "Bounded provider acceptance receipt" in capsys.readouterr().out

    broken = copy.deepcopy(valid_receipt())
    broken["request_count"] = 1
    path.write_text(json.dumps(broken))
    assert receipt_tool.main([str(path)]) == 2
    assert "one bounded refresh" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("harness", "secret_kind", "expected"),
    [
        ("codex", "openai_codex", True),
        ("codex", "api_key", False),
        ("claude_code", "openai_codex", False),
        ("claude_code", "api_key", False),
    ],
)
def test_supported_means_refresh_eligible_not_accepted(
    harness: str, secret_kind: str, expected: bool
) -> None:
    """Eligibility lets the owner attempt the bounded refresh that produces the
    receipt; the snapshot itself stays unknown until a real observation lands,
    so this flag alone never claims provider acceptance (#130)."""
    row = cast(CodingAccount, SimpleNamespace(harness=harness, secret_kind=secret_kind))

    assert supported(row) is expected
