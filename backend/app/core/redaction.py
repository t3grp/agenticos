"""The one credential detector the platform scrubs text with, before a model or a reader sees it.

The harness recognises vendor key shapes. A credential pasted into a chat just as
often travels inside an address, a query string, a form body or a header, or
carries a prefix of a provider the harness does not list, so these patterns are
added to its own and every caller uses this detector rather than the harness's.
"""

from pydantic_ai_harness import GuardrailResult
from pydantic_ai_harness.guardrails.detectors import secret_data

# A vendor-shaped value keeps its own label and the assignment's name:
# overlapping matches merge under the earliest start, so `query_secret`
# claiming `api_key=sk-...` whole would rename an OpenAI key a query secret
# and eat the name. The shapes mirror the harness defaults and the extra
# vendor patterns below, lengths included, so a short lookalike still falls
# to `query_secret` rather than passing through.
_VENDOR_VALUE = (
    r"(?:sk-ant-[A-Za-z0-9_-]{20,}|sk-(?!ant-)[A-Za-z0-9_-]{20,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}|(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"
    r"|xox[bporas]-[A-Za-z0-9-]{10,}|xapp-\d-[A-Za-z0-9-]{10,}"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}|whsec_[A-Za-z0-9]{20,}"
    r"|AIza[A-Za-z0-9_-]{35}|AQ\.[A-Za-z0-9_-]{40,200}(?![A-Za-z0-9_-])"
    r"|GOCSPX-[A-Za-z0-9_-]{20,}"
    r"|eyJ(?:[A-Za-z0-9_]|-(?!eyJ)){10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|hf_[A-Za-z0-9]{30,}|gsk_[A-Za-z0-9]{40,}|xai-[A-Za-z0-9]{40,}"
    r"|glpat-[A-Za-z0-9_-]{20,}|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
    r"|npm_[A-Za-z0-9]{36}|\d{8,10}:[A-Za-z0-9_-]{35})"
)

PLATFORM_SECRET_PATTERNS: dict[str, str] = {
    "url_credentials": r"(?<=://)[^\s:/?#@\[\]]*:[^\s/?#@\[\]]+(?=@)",
    "query_secret": (
        r"(?i)(?<![A-Za-z0-9_-])(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token"
        r"|id[_-]?token|auth[_-]?token|token|client[_-]?secret|secret|password|passwd|pwd)"
        r"=(?!\[redacted:)(?!" + _VENDOR_VALUE + r")[^&;\s#\"'<>]+"
    ),
    "basic_authorization": (
        r"(?i)\bauthorization[\"']?\s*[:=]\s*[\"']?basic\s+[A-Za-z0-9+/]+={0,2}"
    ),
    "bearer_authorization": (
        r"(?i)\bauthorization[\"']?\s*[:=]\s*[\"']?bearer\s+[A-Za-z0-9._~+/-]+=*"
    ),
    "bearer_token": (
        r"(?i)\bbearer\s+(?=[A-Za-z0-9._~+/-]*\d)(?=[A-Za-z0-9._~+/-]*[A-Za-z])"
        r"[A-Za-z0-9._~+/-]{16,}=*"
    ),
    "huggingface_token": r"\bhf_[A-Za-z0-9]{30,}",
    "groq_key": r"\bgsk_[A-Za-z0-9]{40,}",
    "xai_key": r"\bxai-[A-Za-z0-9]{40,}",
    "gitlab_token": r"\bglpat-[A-Za-z0-9_-]{20,}",
    "sendgrid_key": r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}",
    "npm_token": r"\bnpm_[A-Za-z0-9]{36}\b",
    "telegram_bot_token": r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
}

UNSCANNED_PLACEHOLDER = "[redacted:unscanned]"
"""What replaces text too long for the detector to normalize and scan."""

_vendor_keys = secret_data()
_platform_shapes = secret_data(only=(), extra=PLATFORM_SECRET_PATTERNS)


def redact_secrets(text: str) -> GuardrailResult:
    """Redact vendor key shapes, then the platform's shapes around what is left.

    One detector merges overlapping matches under the earliest, so a vendor key
    in `api_key=...` would take the parameter's label. Run apart, the key keeps
    its vendor's label and the parameter's name stays readable. Text the detector
    refuses to scan is replaced whole, so every caller fails closed.
    """
    cleaned = text
    for detect in (_vendor_keys, _platform_shapes):
        verdict = detect(cleaned)
        if verdict.action == "block":
            return GuardrailResult.replace(UNSCANNED_PLACEHOLDER)
        if verdict.action == "replace":
            cleaned = str(verdict.replacement)
    return GuardrailResult.replace(cleaned) if cleaned != text else GuardrailResult.allow()


def scrubbed(text: str) -> str:
    """`text` with every credential this detector finds replaced by its placeholder."""
    verdict = redact_secrets(text)
    return str(verdict.replacement) if verdict.action == "replace" else text


def holds_credential(value: object) -> bool:
    """Whether a string, or any string inside a JSON value - a key as much as a value - holds
    a credential this detector finds."""
    if isinstance(value, str):
        return bool(value) and redact_secrets(value).action == "replace"
    if isinstance(value, list):
        return any(holds_credential(item) for item in value)
    if isinstance(value, dict):
        return any(holds_credential(key) or holds_credential(item) for key, item in value.items())
    return False
