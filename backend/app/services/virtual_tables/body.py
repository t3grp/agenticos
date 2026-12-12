"""A record's page body: free-form Markdown below its fields, on every table.

The body is not a column. It needs no schema change to exist, cannot be
renamed or archived away, and never enters `values` or list, query or
export payloads. In-table search matches its text - under the same row
visibility as the listing, so a match cannot reveal a hidden record - but
returns only the record. The body itself is read and written only through
these operations (the HTTP routes and the platform MCP body tools),
behind the same authority as the record itself: table access, the row policy
and per-record grants, including a record-grant writer who cannot create or
delete records. An archived table's bodies stay readable and refuse writes.

A body write is deliberately not a record update. It moves only
`body_revision`, writes no record-history row, queues no trigger event and
does not touch the record's revision or timestamps, so a task board's
lifecycle never reschedules because somebody edited a task's page. That is
also the trigger decision: no trigger event fires on a body edit,
deliberately - autosave would storm record-update workflows, and a
watched-body option can revisit it if a workflow ever needs page changes.
Export stays out. The prior body is kept as page history (slice 5):
bounded snapshots, one per autosave burst, restorable under the same
authority.
"""

import asyncio
from typing import IO
from uuid import UUID, uuid4

from app.core.exceptions import AuthorizationError, NotFoundError
from app.core.permissions import AuthContext, Perm
from app.db.models.virtual_table import (
    VirtualTable,
    VirtualTableBodyAttachment,
    VirtualTableMedia,
    VirtualTableRecord,
)
from app.repositories import virtual_table_repo
from app.schemas.virtual_table import (
    RecordBodyHistoryEntry,
    RecordBodyHistoryList,
    RecordBodyRead,
    RecordBodyRestore,
    RecordBodyUpdate,
)
from app.services.file_storage import get_file_storage
from app.services.virtual_tables import quotas
from app.services.virtual_tables._base import Operations
from app.services.virtual_tables.attachments import (
    ValidatedAttachment,
    attachment_prefix,
    validate_attachment,
)
from app.services.virtual_tables.exceptions import RevisionConflictError
from app.services.virtual_tables.media import validate_image
from app.services.virtual_tables.record_access import can_write_record
from app.services.virtual_tables.row_policy import may_view_row


class BodyOperations(Operations):
    """Reading and writing one record's page body."""

    async def get_record_body(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID
    ) -> RecordBodyRead:
        """The body, for a caller who may see the record; otherwise a 404."""
        table = await self._load_table(ctx, table_id, Perm.TABLES_VIEW)
        record = await self._body_record(ctx, table, record_id)
        columns = await self._columns(table)
        if not await may_view_row(
            self.db, ctx, table, columns, record.values, record_id=record.id
        ):
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        writable = await can_write_record(
            self.db, ctx, table, record.id, columns, record.values
        )
        return self._body_read(record, writable=writable)

    async def update_record_body(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID, data: RecordBodyUpdate
    ) -> RecordBodyRead:
        """Replace the body at `expected_revision`; a stale one writes nothing.

        The body revision is checked under the record's row lock, so of two
        writers holding the same expected revision exactly one wins and the
        other is refused with the current revision. A write that would leave
        the body as it is changes nothing and keeps its revision.

        Raises:
            RevisionConflictError: Someone changed the body since it was read.
            NotFoundError: There is no such record, or none this caller may see.
            AuthorizationError: The caller may see the record but not write it.
        """
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        self._ensure_live(table)
        record = await self._body_record(ctx, table, record_id, for_update=True)
        await self._require_write(ctx, table, record)
        if record.body_revision != data.expected_revision:
            raise RevisionConflictError(
                record_id=record.id,
                expected_revision=data.expected_revision,
                current_revision=record.body_revision,
            )
        if record.body_markdown != data.body_markdown:
            async with self.db.begin_nested():
                await virtual_table_repo.snapshot_record_body(
                    self.db,
                    record,
                    organization_id=ctx.organization_id,
                    table_id=table.id,
                    actor_user_id=ctx.user_id,
                )
                await virtual_table_repo.update_record_body(
                    self.db,
                    record,
                    body_markdown=data.body_markdown,
                    body_revision=record.body_revision + 1,
                )
                await quotas.enforce_storage(self.db, ctx, table.id)
        return self._body_read(record, writable=True)

    async def list_record_body_history(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID
    ) -> RecordBodyHistoryList:
        """Prior body revisions for a caller who may see the record."""
        table = await self._load_table(ctx, table_id, Perm.TABLES_VIEW)
        record = await self._body_record(ctx, table, record_id)
        await self._require_view(ctx, table, record)
        entries = await virtual_table_repo.list_record_body_history(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
        )
        return RecordBodyHistoryList(
            record_id=record.id,
            entries=[
                RecordBodyHistoryEntry(
                    body_revision=entry.body_revision,
                    actor_user_id=entry.actor_user_id,
                    created_at=entry.created_at,
                )
                for entry in entries
            ],
        )

    async def get_record_body_history_entry(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID, body_revision: int
    ) -> RecordBodyRead:
        """One prior body, for preview; access names current write authority."""
        table = await self._load_table(ctx, table_id, Perm.TABLES_VIEW)
        record = await self._body_record(ctx, table, record_id)
        await self._require_view(ctx, table, record)
        entry = await virtual_table_repo.get_record_body_history_entry(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
            body_revision=body_revision,
        )
        if entry is None:
            raise NotFoundError(
                message="Body revision not found",
                details={"record_id": record.id, "body_revision": body_revision},
            )
        columns = await self._columns(table)
        writable = await can_write_record(
            self.db, ctx, table, record.id, columns, record.values
        )
        return RecordBodyRead(
            record_id=record.id,
            body_markdown=entry.body_markdown,
            body_revision=entry.body_revision,
            access="write" if writable else "read",
        )

    async def restore_record_body(
        self,
        ctx: AuthContext,
        table_id: UUID,
        record_id: UUID,
        body_revision: int,
        data: RecordBodyRestore,
    ) -> RecordBodyRead:
        """Restore a prior body as a new revision; the current body is kept.

        Same authority, archived refusal, revision conflict and quota as a
        body write, because it is one: the restored text lands through
        `update_record_body`, which snapshots what it replaces.
        """
        table = await self._load_table(ctx, table_id, Perm.TABLES_VIEW)
        record = await self._body_record(ctx, table, record_id)
        await self._require_view(ctx, table, record)
        entry = await virtual_table_repo.get_record_body_history_entry(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
            body_revision=body_revision,
        )
        if entry is None:
            raise NotFoundError(
                message="Body revision not found",
                details={"record_id": record.id, "body_revision": body_revision},
            )
        return await self.update_record_body(
            ctx,
            table_id,
            record_id,
            RecordBodyUpdate(
                body_markdown=entry.body_markdown,
                expected_revision=data.expected_revision,
            ),
        )

    async def _require_view(
        self, ctx: AuthContext, table: VirtualTable, record: VirtualTableRecord
    ) -> None:
        columns = await self._columns(table)
        if not await may_view_row(
            self.db, ctx, table, columns, record.values, record_id=record.id
        ):
            raise NotFoundError(
                message="Record not found", details={"record_id": record.id}
            )

    async def upload_body_image(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID, data: bytes
    ) -> VirtualTableMedia:
        """Paste an image into one record's page, under the record's authority.

        The table-wide upload needs table edit, which a record-grant writer
        does not hold; this route asks only whether the caller may write this
        record's page. Bytes land in the same table media store, counted in
        the same quota, and reads follow the referencing record.
        """
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        self._ensure_live(table)
        record = await self._body_record(ctx, table, record_id)
        await self._require_write(ctx, table, record)
        mime = validate_image(data)
        async with self.db.begin_nested():
            media = await virtual_table_repo.create_media(
                self.db,
                organization_id=ctx.organization_id,
                table_id=table.id,
                mime_type=mime,
                data=data,
            )
            await quotas.enforce_storage(self.db, ctx, table.id)
        return media

    async def discard_body_image(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID, media_id: UUID
    ) -> None:
        """Release an abandoned page upload; referenced images are retained."""
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        record = await self._body_record(ctx, table, record_id)
        await self._require_write(ctx, table, record)
        await virtual_table_repo.delete_unused_media(
            self.db, organization_id=ctx.organization_id, table_id=table.id, media_id=media_id
        )

    async def upload_body_attachment(
        self,
        ctx: AuthContext,
        table_id: UUID,
        record_id: UUID,
        *,
        filename: str,
        source: IO[bytes],
    ) -> tuple[VirtualTableBodyAttachment, ValidatedAttachment]:
        """Attach a video/file to one record's page, under the record's authority.

        The row is admitted against the storage quota before any byte lands,
        so a quota refusal leaves no orphan object; a failed object write
        rolls the row back with the request. The organization's storage lock
        is therefore held for the write - bounded by the 50 MiB cap, and the
        price of quota-before-bytes without a reservation protocol.
        """
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        self._ensure_live(table)
        record = await self._body_record(ctx, table, record_id)
        await self._require_write(ctx, table, record)
        size, header = await asyncio.to_thread(_measure, source)
        validated = validate_attachment(filename, size, header)
        attachment_id = uuid4()
        storage_path = (
            f"{attachment_prefix(ctx.organization_id, table.id, record.id)}/"
            f"{attachment_id}-{validated.filename}"
        )
        async with self.db.begin_nested():
            attachment = await virtual_table_repo.create_body_attachment(
                self.db,
                attachment_id=attachment_id,
                organization_id=ctx.organization_id,
                table_id=table.id,
                record_id=record.id,
                filename=validated.filename,
                mime_type=validated.mime_type,
                size=size,
                storage_path=storage_path,
                created_by=ctx.user_id,
            )
            await quotas.enforce_storage(self.db, ctx, table.id)
        await asyncio.to_thread(source.seek, 0)
        await get_file_storage().save_stream_at(storage_path, source)
        return attachment, validated

    async def read_body_attachment(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID, attachment_id: UUID
    ) -> VirtualTableBodyAttachment:
        """One attachment, for a caller who may see its record; otherwise a 404.

        Authority is the record's own - table access, row policy and grants -
        rechecked on every read, range requests included, so revoking access
        takes effect at once. An archived table's attachments stay readable.
        There is no table-view fallback for unreferenced uploads: an
        attachment names its record, so nobody else's page can leak it.
        """
        table = await self._load_table(ctx, table_id, Perm.TABLES_VIEW)
        record = await self._body_record(ctx, table, record_id)
        columns = await self._columns(table)
        if not await may_view_row(
            self.db, ctx, table, columns, record.values, record_id=record.id
        ):
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        attachment = await virtual_table_repo.get_body_attachment(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
            attachment_id=attachment_id,
        )
        if attachment is None:
            raise NotFoundError(
                message="Attachment not found", details={"attachment_id": attachment_id}
            )
        return attachment

    async def discard_body_attachment(
        self, ctx: AuthContext, table_id: UUID, record_id: UUID, attachment_id: UUID
    ) -> None:
        """Release an abandoned page upload; referenced attachments are retained."""
        await quotas.lock_storage(self.db, ctx)
        table = await self._load_table(
            ctx, table_id, Perm.TABLES_EDIT, share=True, alternative_perm=Perm.TABLES_VIEW
        )
        self._ensure_live(table)
        record = await self._body_record(ctx, table, record_id)
        await self._require_write(ctx, table, record)
        storage_path = await virtual_table_repo.delete_unused_body_attachment(
            self.db,
            organization_id=ctx.organization_id,
            table_id=table.id,
            record_id=record.id,
            attachment_id=attachment_id,
        )
        if storage_path is not None:
            from app.worker.tasks.teardown_tasks import queue_external_state_cleanup

            await queue_external_state_cleanup(
                self.db, [], [], required_paths=[storage_path]
            )

    async def _require_write(
        self, ctx: AuthContext, table: VirtualTable, record: VirtualTableRecord
    ) -> None:
        columns = await self._columns(table)
        if await can_write_record(self.db, ctx, table, record.id, columns, record.values):
            return
        if not await may_view_row(
            self.db, ctx, table, columns, record.values, record_id=record.id
        ):
            raise NotFoundError(
                message="Record not found", details={"record_id": record.id}
            )
        raise AuthorizationError(
            message="You do not have permission to write this record's page",
            details={"record_id": record.id},
        )

    async def _body_record(
        self,
        ctx: AuthContext,
        table: VirtualTable,
        record_id: UUID,
        *,
        for_update: bool = False,
    ) -> VirtualTableRecord:
        record = await virtual_table_repo.get_record_with_body(
            self.db,
            record_id,
            table_id=table.id,
            organization_id=ctx.organization_id,
            for_update=for_update,
        )
        if record is None:
            raise NotFoundError(message="Record not found", details={"record_id": record_id})
        return record

    @staticmethod
    def _body_read(record: VirtualTableRecord, *, writable: bool) -> RecordBodyRead:
        return RecordBodyRead(
            record_id=record.id,
            body_markdown=record.body_markdown,
            body_revision=record.body_revision,
            access="write" if writable else "read",
        )


def _measure(source: IO[bytes]) -> tuple[int, bytes]:
    """An upload's length and first bytes, without loading it whole."""
    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    return size, source.read(8192)
