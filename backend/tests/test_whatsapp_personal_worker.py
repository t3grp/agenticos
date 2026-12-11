"""Personal WhatsApp lifecycle jobs are dispatchable and periodically recovered."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.worker import handlers, jobs, schedules
from app.worker.tasks import whatsapp_personal_tasks as tasks

pytestmark = pytest.mark.anyio


async def test_personal_lifecycle_jobs_dispatch_and_sweep(monkeypatch):
    service = MagicMock()
    service.start = AsyncMock()
    service.stop = AsyncMock()
    service.sweep = AsyncMock(return_value=2)
    service.expire_auth_retention = AsyncMock()
    monkeypatch.setattr(tasks, "WhatsAppPersonalCleanupService", lambda: service)
    account, org, generation = uuid4(), uuid4(), uuid4()
    start = jobs.StartWhatsAppPersonal(
        account_id=account, organization_id=org, generation=generation
    )
    stop = jobs.StopWhatsAppPersonal(
        cleanup_id=uuid4(), account_id=account, organization_id=org, generation=generation
    )
    await tasks.start(start)
    await tasks.stop(stop)
    assert await tasks.sweep() == 2
    service.start.assert_awaited_once_with(start)
    service.stop.assert_awaited_once_with(stop)
    service.sweep.assert_awaited_once_with()
    for task in (
        jobs.START_WHATSAPP_PERSONAL,
        jobs.STOP_WHATSAPP_PERSONAL,
        jobs.SWEEP_WHATSAPP_PERSONAL,
    ):
        assert task.kind in jobs.TASKS
        assert task.kind in handlers.production()
    assert any(schedule.task == jobs.SWEEP_WHATSAPP_PERSONAL for schedule in schedules.SCHEDULES)
