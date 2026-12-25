"""Check report and message links after an account's delete cascades finish.

Revision ID: 0514_defer_account_delete_fks
Revises: 0513_merge_t3_v11320
Create Date: 2026-12-25

Deleting an account deletes the person's conversations and their messages
and clears the person from reports about them and from the messages they
wrote. Rows written in the same transaction are rechecked by PostgreSQL
when one `SET NULL` updates them, so an immediate check can see the
conversation or the message already gone before its own `SET NULL` or
cascade action has run, and the delete fails on
`content_reports_conversation_id_fkey`,
`content_reports_message_id_fkey` or `messages_conversation_id_fkey`.
Which action runs first follows the RI trigger names, which end in their
OID, so the outcome differs between databases - it ejected a merge-queue
run whose shard order had re-created one of the neighbouring constraints,
while the same tree passed elsewhere.

Defer the three checks, as `0358_defer_dataset_source_links` does for
dataset source links. The `SET NULL` and cascade actions still run during
the delete; a reference left dangling fails at commit. ALTER preserves the
constraints, their actions, indexes and stored rows. A five-second lock
timeout bounds the catalog lock wait. Downgrade restores the immediate
checks and their former sensitivity to trigger order.
"""

from alembic import op

revision: str = "0514_defer_account_delete_fks"
down_revision: str = "0513_merge_t3_v11320"
branch_labels: None = None
depends_on: None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE content_reports ALTER CONSTRAINT "
        "content_reports_message_id_fkey DEFERRABLE INITIALLY DEFERRED"
    )
    op.execute(
        "ALTER TABLE content_reports ALTER CONSTRAINT "
        "content_reports_conversation_id_fkey DEFERRABLE INITIALLY DEFERRED"
    )
    op.execute(
        "ALTER TABLE messages ALTER CONSTRAINT "
        "messages_conversation_id_fkey DEFERRABLE INITIALLY DEFERRED"
    )


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "ALTER TABLE messages ALTER CONSTRAINT "
        "messages_conversation_id_fkey NOT DEFERRABLE INITIALLY IMMEDIATE"
    )
    op.execute(
        "ALTER TABLE content_reports ALTER CONSTRAINT "
        "content_reports_conversation_id_fkey NOT DEFERRABLE INITIALLY IMMEDIATE"
    )
    op.execute(
        "ALTER TABLE content_reports ALTER CONSTRAINT "
        "content_reports_message_id_fkey NOT DEFERRABLE INITIALLY IMMEDIATE"
    )
