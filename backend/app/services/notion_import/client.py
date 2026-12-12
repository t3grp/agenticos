"""A read-only Notion API client with cursor pagination and backoff.

Slice 1 never writes to Notion. The transport is injectable so tests (and a
future service wiring) supply the HTTP call; the default transport uses
httpx against the fixed ``api.notion.com`` host. The token is resolved per
request from the config reference and is never stored, logged or included
in an exception.
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from app.services.notion_import.config import ImportConfig

NOTION_VERSION = "2022-06-28"
BASE_URL = "https://api.notion.com/v1"


class Transport(Protocol):
    def __call__(
        self, method: str, url: str, headers: dict[str, str], body: dict[str, Any] | None
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        """One HTTP call: (status, response headers, parsed JSON body)."""
        ...


class NotionApiError(RuntimeError):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"Notion API request failed: HTTP {status} ({code})")
        self.status = status
        self.code = code


@dataclass(frozen=True)
class BackoffPolicy:
    """Retry 429/529/5xx with exponential backoff, honouring Retry-After."""

    max_retries: int = 5
    base_seconds: float = 1.0
    max_seconds: float = 60.0

    def delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), self.max_seconds)
            except ValueError:
                pass
        return min(self.base_seconds * (2**attempt), self.max_seconds)


def _httpx_transport(
    method: str, url: str, headers: dict[str, str], body: dict[str, Any] | None
) -> tuple[int, dict[str, str], dict[str, Any]]:
    import httpx  # local: the planning core stays importable without deps

    response = httpx.request(method, url, headers=headers, json=body, timeout=30.0)
    try:
        parsed = response.json()
    except ValueError:
        parsed = {}
    return response.status_code, dict(response.headers), parsed if isinstance(parsed, dict) else {}


class NotionClient:
    def __init__(
        self,
        config: ImportConfig,
        *,
        transport: Transport | None = None,
        vault_resolver: Callable[[str], str] | None = None,
        backoff: BackoffPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._transport = transport or _httpx_transport
        self._vault_resolver = vault_resolver
        self._backoff = backoff or BackoffPolicy()
        self._sleep = sleep

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        token = self._config.resolve_token(self._vault_resolver)
        headers = {
            "Authorization": f"Bearer {token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        }
        attempt = 0
        while True:
            status, response_headers, parsed = self._transport(
                method, f"{BASE_URL}{path}", headers, body
            )
            if status < 400:
                return parsed
            retryable = status in (429, 529) or status >= 500
            if not retryable or attempt >= self._backoff.max_retries:
                raise NotionApiError(status, str(parsed.get("code", "unknown")))
            retry_after = response_headers.get("Retry-After") or response_headers.get("retry-after")
            self._sleep(self._backoff.delay(attempt, retry_after))
            attempt += 1

    def _paginate(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        cursor: str | None = None
        while True:
            payload = dict(body or {})
            payload.setdefault("page_size", 100)
            if cursor:
                payload["start_cursor"] = cursor
            if method == "GET":
                query = f"?page_size={payload['page_size']}"
                if cursor:
                    query += f"&start_cursor={cursor}"
                page = self._request(method, f"{path}{query}")
            else:
                page = self._request(method, path, payload)
            yield from (item for item in page.get("results", []) if isinstance(item, dict))
            if not page.get("has_more"):
                return
            cursor = str(page.get("next_cursor") or "") or None
            if cursor is None:
                return

    def search_databases(self) -> list[dict[str, Any]]:
        return list(
            self._paginate(
                "POST", "/search", {"filter": {"value": "database", "property": "object"}}
            )
        )

    def query_database(self, database_id: str) -> Iterator[dict[str, Any]]:
        return self._paginate("POST", f"/databases/{database_id}/query")

    def block_children(self, block_id: str) -> list[dict[str, Any]]:
        """A page's blocks with children expanded recursively."""
        blocks = list(self._paginate("GET", f"/blocks/{block_id}/children"))
        for block in blocks:
            if block.get("has_children"):
                block["children"] = self.block_children(str(block.get("id", "")))
        return blocks
