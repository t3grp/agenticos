#!/usr/bin/env python3
"""Validate and render a bounded coding-pool provider acceptance receipt (#130).

The live check itself needs an owner-approved real Codex OAuth account and is
run by hand through Settings, Profile, Coding accounts, Refresh usage: one
bounded metadata refresh per pooled account, no coding task or model turn.
This tool never calls a provider and never sees a credential. It takes the
operator's hand-recorded observations as JSON, rejects anything outside an
allowlisted shape (unknown keys, secret-like values, unbounded counts), and
renders the redacted receipt that is attached to the issue. Field names are
recorded, never snapshot values, account identifiers or provider payloads.

Usage::

    python scripts/coding_pool_acceptance_receipt.py --template
    python scripts/coding_pool_acceptance_receipt.py receipt.json
    python scripts/coding_pool_acceptance_receipt.py receipt.json --format json

Exits 0 with the rendered receipt, 2 when the input is not a valid receipt.
Validation errors name the offending field only; values are never echoed.
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

MAX_ACCOUNTS = 10
STATUSES = {
    "available",
    "busy",
    "rate_limited",
    "quota_exhausted",
    "capacity_unavailable",
    "authentication_required",
    "disabled",
    "unknown",
}
REASON_CODES = {
    "provider_contract_unverified",
    "telemetry_unavailable",
    "missing_observation_window",
    "invalid_observation_timezone",
    "invalid_validity_timezone",
    "clock_skew",
    "stale_observation",
    "usage_windows_unavailable",
    "provider_reported_rate_limit",
    "provider_authentication_required",
    "provider_capacity_unavailable",
    "provider_busy",
    "provider_identity_mismatch",
    "provider_readiness_unavailable",
    "provider_reported_quota_exhausted",
    "runtime_version_unsupported",
    "model_catalog_unverified",
    "telemetry_unsupported",
    "probe_timeout",
}
SNAPSHOT_FIELDS = {
    "status",
    "observed_at",
    "observation_age_seconds",
    "valid_until",
    "source",
    "windows",
    "reason_code",
}
WINDOW_NAMES = {"primary", "secondary"}
ENVIRONMENTS = {"staging", "production", "local"}
TOP_KEYS = {
    "schema_version",
    "issue",
    "adapter",
    "environment",
    "recorded_at",
    "release",
    "codex_runtime_version",
    "owner_approval",
    "account_count",
    "request_count",
    "accounts",
}
ACCOUNT_KEYS = {"pool_member", "snapshot"}
SNAPSHOT_KEYS = {
    "status",
    "source",
    "reason_code",
    "fields_observed",
    "windows",
    "model_catalog_status",
}
WINDOW_KEYS = {"name", "unit", "used_present", "resets_at_present", "window_duration_present"}
VERSION = re.compile(r"^v?\d+\.\d+\.\d+(?:-[a-z0-9.]+)?$")
SECRET_LIKE = re.compile(
    r"(@|bearer\s|sk-[a-z0-9]|eyj[a-z0-9_-]{8,}\.|"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
    r"[a-z0-9+/=_-]{32,})",
    re.IGNORECASE,
)


def _secret_like(value: object, path: str, errors: list[str]) -> None:
    if isinstance(value, str) and SECRET_LIKE.search(value):
        errors.append(f"{path}: value looks like an identifier or secret; record field names only")
    elif isinstance(value, dict):
        for key, item in value.items():
            _secret_like(item, f"{path}.{key}", errors)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _secret_like(item, f"{path}[{index}]", errors)


def _keys(
    value: object, allowed: set[str], path: str, errors: list[str]
) -> dict[str, object] | None:
    if not isinstance(value, dict):
        errors.append(f"{path}: must be an object")
        return None
    unknown = sorted(set(value) - allowed)
    missing = sorted(allowed - set(value))
    if unknown:
        errors.append(f"{path}: unknown keys {unknown}; only allowlisted fields may be recorded")
    if missing:
        errors.append(f"{path}: missing keys {missing}")
    return value


def _count(value: object, path: str, errors: list[str]) -> int | None:
    if type(value) is not int or not 1 <= value <= MAX_ACCOUNTS:
        errors.append(f"{path}: must be an integer between 1 and {MAX_ACCOUNTS}")
        return None
    return value


def _window(value: object, path: str, errors: list[str]) -> None:
    window = _keys(value, WINDOW_KEYS, path, errors)
    if window is None:
        return
    if window.get("name") not in WINDOW_NAMES:
        errors.append(f"{path}.name: must be one of {sorted(WINDOW_NAMES)}")
    if window.get("unit") != "percent":
        errors.append(f"{path}.unit: the pinned Codex adapter reports percent windows only")
    for flag in ("used_present", "resets_at_present", "window_duration_present"):
        if type(window.get(flag)) is not bool:
            errors.append(f"{path}.{flag}: must be true or false, never the value itself")


def _snapshot(value: object, path: str, errors: list[str]) -> None:
    snapshot = _keys(value, SNAPSHOT_KEYS, path, errors)
    if snapshot is None:
        return
    status = snapshot.get("status")
    if status not in STATUSES:
        errors.append(f"{path}.status: must be one of {sorted(STATUSES)}")
    if snapshot.get("source") not in {"native_runtime", "unavailable"}:
        errors.append(f"{path}.source: must be native_runtime or unavailable")
    reason = snapshot.get("reason_code")
    if reason is not None and reason not in REASON_CODES:
        errors.append(f"{path}.reason_code: not a known usage reason code")
    if status == "unknown" and reason is None:
        errors.append(f"{path}.reason_code: an unknown snapshot must say why")
    fields = snapshot.get("fields_observed")
    if not isinstance(fields, list) or not fields or len(set(map(str, fields))) != len(fields):
        errors.append(f"{path}.fields_observed: must be a non-empty list without duplicates")
        fields = []
    elif not set(fields) <= SNAPSHOT_FIELDS:
        errors.append(f"{path}.fields_observed: only {sorted(SNAPSHOT_FIELDS)} may be recorded")
    windows = snapshot.get("windows")
    if not isinstance(windows, list) or len(windows) > len(WINDOW_NAMES):
        errors.append(f"{path}.windows: must list at most the primary and secondary windows")
        windows = []
    for index, window in enumerate(windows):
        _window(window, f"{path}.windows[{index}]", errors)
    names = [w.get("name") for w in windows if isinstance(w, dict)]
    if len(set(map(str, names))) != len(names):
        errors.append(f"{path}.windows: each window may appear once")
    if status == "available":
        if snapshot.get("source") != "native_runtime" or not windows:
            errors.append(
                f"{path}: available requires a native_runtime source and a reported window"
            )
        required = {"status", "observed_at", "valid_until", "source", "windows"}
        if not required <= set(fields):
            errors.append(f"{path}.fields_observed: available requires {sorted(required)}")
    if snapshot.get("model_catalog_status") not in {"advertised", "unknown"}:
        errors.append(f"{path}.model_catalog_status: must be advertised or unknown")


def validate(receipt: object) -> list[str]:
    """Return every reason this is not a bounded, redacted acceptance receipt."""
    errors: list[str] = []
    _secret_like(receipt, "receipt", errors)
    top = _keys(receipt, TOP_KEYS, "receipt", errors)
    if top is None:
        return errors
    if top.get("schema_version") != 1:
        errors.append("receipt.schema_version: must be 1")
    if top.get("issue") != 130:
        errors.append("receipt.issue: must be 130")
    if top.get("adapter") != "codex_openai_codex":
        errors.append("receipt.adapter: only the Codex OAuth adapter is in scope")
    if top.get("environment") not in ENVIRONMENTS:
        errors.append(f"receipt.environment: must be one of {sorted(ENVIRONMENTS)}")
    recorded = top.get("recorded_at")
    try:
        parsed = datetime.fromisoformat(str(recorded).replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        errors.append("receipt.recorded_at: must be an ISO 8601 timestamp with a timezone")
    for field in ("release", "codex_runtime_version"):
        if not isinstance(top.get(field), str) or not VERSION.fullmatch(str(top[field])):
            errors.append(f"receipt.{field}: must be a version such as 1.120.0-t3.1")
    if top.get("owner_approval") is not True:
        errors.append("receipt.owner_approval: the account owner must approve the credential use")
    accounts = _count(top.get("account_count"), "receipt.account_count", errors)
    requests = _count(top.get("request_count"), "receipt.request_count", errors)
    if accounts is not None and requests is not None and requests != accounts:
        errors.append("receipt.request_count: exactly one bounded refresh per pooled account")
    entries = top.get("accounts")
    if not isinstance(entries, list):
        errors.append("receipt.accounts: must be a list with one entry per account")
        return errors
    if accounts is not None and len(entries) != accounts:
        errors.append("receipt.accounts: must hold one entry per counted account")
    for index, entry in enumerate(entries):
        path = f"receipt.accounts[{index}]"
        account = _keys(entry, ACCOUNT_KEYS, path, errors)
        if account is None:
            continue
        if account.get("pool_member") is not True:
            errors.append(f"{path}.pool_member: acceptance covers pooled accounts only")
        _snapshot(account.get("snapshot"), f"{path}.snapshot", errors)
    return errors


def render_markdown(receipt: dict[str, object]) -> str:
    """Render the validated receipt as the issue comment that records acceptance."""
    lines = [
        "## Bounded provider acceptance receipt (#130)",
        "",
        f"- Adapter: `{receipt['adapter']}` (Codex harness, ChatGPT sign-in)",
        f"- Environment: {receipt['environment']}; release `{receipt['release']}`; "
        f"Codex runtime `{receipt['codex_runtime_version']}`",
        f"- Recorded at: {receipt['recorded_at']}",
        "- Owner approval for credential use: yes",
        f"- Accounts: {receipt['account_count']}; bounded refresh requests: {receipt['request_count']} "
        "(one per pooled account, no coding task or model turn)",
        "",
        "| Account | Status | Source | Reason | Snapshot fields observed | Windows | Model catalog |",
        "|---|---|---|---|---|---|---|",
    ]
    entries = receipt["accounts"]
    if not isinstance(entries, list):
        raise TypeError("render only a validated receipt")
    for index, entry in enumerate(entries, start=1):
        snapshot = entry["snapshot"]
        fields = ", ".join(f"`{field}`" for field in snapshot["fields_observed"])
        windows = ", ".join(
            f"{w['name']} ({w['unit']}, used {'present' if w['used_present'] else 'absent'}, "
            f"reset {'present' if w['resets_at_present'] else 'absent'}, "
            f"duration {'present' if w['window_duration_present'] else 'absent'})"
            for w in snapshot["windows"]
        )
        lines.append(
            f"| pooled account {index} | {snapshot['status']} | {snapshot['source']} | "
            f"{snapshot['reason_code'] or 'none'} | {fields} | {windows or 'none'} | "
            f"{snapshot['model_catalog_status']} |"
        )
    lines += [
        "",
        "No credentials, provider account identifiers, snapshot values or raw provider "
        "payloads are recorded. Validated with `scripts/coding_pool_acceptance_receipt.py`.",
    ]
    return "\n".join(lines) + "\n"


def template() -> dict[str, object]:
    """A shape to fill in by hand after the live run; it does not validate as-is."""
    return {
        "schema_version": 1,
        "issue": 130,
        "adapter": "codex_openai_codex",
        "environment": "staging",
        "recorded_at": None,
        "release": None,
        "codex_runtime_version": "0.160.0",
        "owner_approval": False,
        "account_count": 1,
        "request_count": 1,
        "accounts": [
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
            }
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("receipt", nargs="?", help="receipt JSON file, or - for stdin")
    parser.add_argument("--template", action="store_true", help="print the blank receipt shape")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    if args.template:
        print(json.dumps(template(), indent=2))
        return 0
    if not args.receipt:
        parser.error("a receipt file is required unless --template is given")
    raw = sys.stdin.read() if args.receipt == "-" else Path(args.receipt).read_text()
    try:
        receipt = json.loads(raw)
    except json.JSONDecodeError:
        print("receipt: not valid JSON", file=sys.stderr)
        return 2
    errors = validate(receipt)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        print(render_markdown(receipt), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
