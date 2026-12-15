"""Queue upkeep sweeps: batched, bounded by the retention cutoff, and counted."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.worker.tasks import background_tasks

pytestmark = pytest.mark.anyio


def _sessions(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    db = MagicMock()

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(background_tasks, "get_db_context", session)
    return db


async def test_webhook_receipts_are_swept_in_batches_past_the_retention_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Receipts are the replay window: old ones go, in batches, and the count
    says how many went."""
    db = _sessions(monkeypatch)
    monkeypatch.setattr(background_tasks, "_BATCH", 2)
    delete = AsyncMock(side_effect=[2, 2, 1])
    monkeypatch.setattr(
        background_tasks.agent_trigger_repo, "delete_webhook_receipts_before", delete
    )
    before = datetime.now(UTC) - timedelta(
        days=background_tasks.settings.TRIGGER_WEBHOOK_RECEIPT_RETENTION_DAYS
    )

    assert await background_tasks.sweep_webhook_receipts() == 5

    assert delete.await_count == 3
    for call in delete.await_args_list:
        assert call.args == (db,)
        assert call.kwargs["limit"] == 2
        assert (
            before
            <= call.kwargs["cutoff"]
            <= datetime.now(UTC)
            - timedelta(days=background_tasks.settings.TRIGGER_WEBHOOK_RECEIPT_RETENTION_DAYS - 1)
        )


async def test_a_webhook_receipt_sweep_with_nothing_old_removes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sessions(monkeypatch)
    delete = AsyncMock(return_value=0)
    monkeypatch.setattr(
        background_tasks.agent_trigger_repo, "delete_webhook_receipts_before", delete
    )

    assert await background_tasks.sweep_webhook_receipts() == 0
    delete.assert_awaited_once()
