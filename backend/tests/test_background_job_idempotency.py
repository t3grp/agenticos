"""The idempotent-enqueue key and replay contract (#609), without a database.

The Postgres half - that the unique index really admits one row - is asked of
Postgres in `tests/integration/test_background_job_queue.py`. Here the key
derivation and the savepoint/replay logic are pinned against a fake session,
so a replay that would abort a caller's transaction fails a unit test too.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import AlreadyExistsError
from app.services import background_jobs
from app.services.background_jobs import derive_idempotency_key, enqueue_idempotent
from app.worker.jobs import INGEST_DOCUMENT, REAP_STALE_RUNS, IngestDocument, Tick

pytestmark = pytest.mark.anyio


def test_the_key_is_stable_and_separates_organization_kind_source_and_version() -> None:
    organization_id = uuid4()
    key = derive_idempotency_key(organization_id=organization_id, kind="extract", source_id="msg-1")
    assert key == derive_idempotency_key(
        organization_id=organization_id, kind="extract", source_id="msg-1"
    )
    assert key.startswith("extract:")
    assert "msg-1" not in key
    assert len(key) <= 255
    variants = {
        derive_idempotency_key(organization_id=uuid4(), kind="extract", source_id="msg-1"),
        derive_idempotency_key(organization_id=organization_id, kind="match", source_id="msg-1"),
        derive_idempotency_key(organization_id=organization_id, kind="extract", source_id="msg-2"),
        derive_idempotency_key(
            organization_id=organization_id,
            kind="extract",
            source_id="msg-1",
            version=2,
        ),
    }
    assert key not in variants
    assert len(variants) == 4


def test_the_key_refuses_an_empty_source_or_a_version_below_one() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        derive_idempotency_key(organization_id=uuid4(), kind="extract", source_id=" ")
    with pytest.raises(ValueError, match="at least 1"):
        derive_idempotency_key(
            organization_id=uuid4(), kind="extract", source_id="msg-1", version=0
        )


class _FakeSession:
    """Only the savepoint `enqueue_idempotent` opens; the rest is faked below."""

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        yield


def _payload() -> IngestDocument:
    return IngestDocument(
        rag_document_id=uuid4(),
        collection_name="docs",
        filepath="media/_rag_tmp/x.pdf",
        source_path="x.pdf",
        replace=False,
        attempt=1,
    )


async def test_a_replay_answers_with_the_existing_job(monkeypatch: pytest.MonkeyPatch) -> None:
    organization_id, existing_id = uuid4(), uuid4()
    calls = 0

    async def fake_enqueue(db: Any, task: Any, payload: Any, **kwargs: Any) -> UUID:
        nonlocal calls
        calls += 1
        if calls == 1:
            return existing_id
        raise IntegrityError("insert", {}, Exception("unique violation"))

    async def fake_get(db: Any, *, organization_id: UUID, idempotency_key: str) -> Any:
        return SimpleNamespace(id=existing_id, kind=INGEST_DOCUMENT.kind)

    monkeypatch.setattr(background_jobs, "enqueue", fake_enqueue)
    monkeypatch.setattr(background_jobs.background_job_repo, "get_by_idempotency_key", fake_get)
    key = derive_idempotency_key(
        organization_id=organization_id, kind=INGEST_DOCUMENT.kind, source_id="msg-1"
    )
    first = await enqueue_idempotent(
        _FakeSession(),  # type: ignore[arg-type]
        INGEST_DOCUMENT,
        _payload(),
        organization_id=organization_id,
        idempotency_key=key,
    )
    replay = await enqueue_idempotent(
        _FakeSession(),  # type: ignore[arg-type]
        INGEST_DOCUMENT,
        _payload(),
        organization_id=organization_id,
        idempotency_key=key,
    )
    assert (first.id, first.replayed) == (existing_id, False)
    assert (replay.id, replay.replayed) == (existing_id, True)


async def test_a_key_used_for_another_kind_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_enqueue(db: Any, task: Any, payload: Any, **kwargs: Any) -> UUID:
        raise IntegrityError("insert", {}, Exception("unique violation"))

    async def fake_get(db: Any, *, organization_id: UUID, idempotency_key: str) -> Any:
        return SimpleNamespace(id=uuid4(), kind=INGEST_DOCUMENT.kind)

    monkeypatch.setattr(background_jobs, "enqueue", fake_enqueue)
    monkeypatch.setattr(background_jobs.background_job_repo, "get_by_idempotency_key", fake_get)
    with pytest.raises(AlreadyExistsError):
        await enqueue_idempotent(
            _FakeSession(),  # type: ignore[arg-type]
            REAP_STALE_RUNS,
            Tick(scheduled_for=datetime.now(UTC)),
            organization_id=uuid4(),
            idempotency_key="extract:already-used",
        )


async def test_an_integrity_error_with_no_existing_job_is_reraised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_enqueue(db: Any, task: Any, payload: Any, **kwargs: Any) -> UUID:
        raise IntegrityError("insert", {}, Exception("other violation"))

    async def fake_get(db: Any, *, organization_id: UUID, idempotency_key: str) -> Any:
        return None

    monkeypatch.setattr(background_jobs, "enqueue", fake_enqueue)
    monkeypatch.setattr(background_jobs.background_job_repo, "get_by_idempotency_key", fake_get)
    with pytest.raises(IntegrityError):
        await enqueue_idempotent(
            _FakeSession(),  # type: ignore[arg-type]
            INGEST_DOCUMENT,
            _payload(),
            organization_id=uuid4(),
            idempotency_key="extract:no-existing-job",
        )
