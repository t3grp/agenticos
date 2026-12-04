"""Durable personal WhatsApp start and cleanup dispatch."""

from app.services.whatsapp_personal_linking import WhatsAppPersonalCleanupService
from app.worker.jobs import StartWhatsAppPersonal, StopWhatsAppPersonal


async def start(job: StartWhatsAppPersonal) -> None:
    await WhatsAppPersonalCleanupService().start(job)


async def stop(job: StopWhatsAppPersonal) -> None:
    await WhatsAppPersonalCleanupService().stop(job)


async def sweep() -> int:
    return await WhatsAppPersonalCleanupService().sweep()
