"""Replace the approved/verified/hidden flags with bans.status, and record every change

bans.status: one of resources/bans/ban_status.py. bans.status_changed_at: when it last changed, NULL where the old
data does not say. ban_status_history: one row per change, deleted with the ban.

Existing bans, first match wins: soft-deleted -> lifted; hidden by an evidence request -> disputed when there is an open
report, else awaiting_evidence; hidden -> hidden (what staff rejected can't be told apart); not approved -> pending;
verified -> verified; the rest -> approved.

A hidden or lifted ban gets one history row saying what it was before, because making it visible again restores that. Bans
in the other statuses get none: their history starts with their next change.

The three flags stay for one release, kept in step by the bot and the website; a later revision drops them.
bans.evidence_requested_at goes: status_changed_at holds the same moment for those bans.

Rows are only inserted into the new table, so the lagging sequences of the converted tables do not affect this.

Revision ID: f1b7c4d9e2a6
Revises: c6f3a8d1e7b4
Create Date: 2026-12-24 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f1b7c4d9e2a6'
down_revision: Union[str, None] = 'c6f3a8d1e7b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The status the flags alone stand for, used for what a hidden or lifted ban was before.
FROM_FLAGS = "CASE WHEN approved = false THEN 'pending' WHEN verified = true THEN 'verified' ELSE 'approved' END"
OPEN_REPORT = ("EXISTS (SELECT 1 FROM ban_reports WHERE ban_reports.ban_id = bans.ban_id "
               "AND ban_reports.status IN ('waiting', 'review'))")


def upgrade() -> None:
    op.add_column('bans', sa.Column('status', sa.String(32), nullable=False, server_default='pending'))
    op.add_column('bans', sa.Column('status_changed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'ban_status_history',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('ban_id', sa.BigInteger(), sa.ForeignKey('bans.ban_id', ondelete='CASCADE'), nullable=False),
        sa.Column('old_status', sa.String(32), nullable=True),
        sa.Column('new_status', sa.String(32), nullable=False),
        sa.Column('changed_by', sa.String(1024), nullable=True),
        sa.Column('source', sa.String(16), nullable=False),
        sa.Column('reason_code', sa.String(64), nullable=True),
        sa.Column('changed_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(f"""
        UPDATE bans SET
            status = CASE
                WHEN deleted_at IS NOT NULL THEN 'lifted'
                WHEN hidden = true AND evidence_requested_at IS NOT NULL AND {OPEN_REPORT} THEN 'disputed'
                WHEN hidden = true AND evidence_requested_at IS NOT NULL THEN 'awaiting_evidence'
                WHEN hidden = true THEN 'hidden'
                ELSE {FROM_FLAGS}
            END,
            status_changed_at = CASE
                WHEN deleted_at IS NOT NULL THEN deleted_at
                WHEN hidden = true THEN evidence_requested_at
                WHEN approved = false THEN created_at
                WHEN verified = true THEN NULL
                ELSE approved_at
            END
    """)
    op.execute(f"""
        INSERT INTO ban_status_history (ban_id, old_status, new_status, source, reason_code, changed_at)
        SELECT ban_id, CASE WHEN deleted_at IS NOT NULL AND hidden = true THEN 'hidden' ELSE {FROM_FLAGS} END,
               status, 'migration', 'migration', COALESCE(status_changed_at, CURRENT_TIMESTAMP)
        FROM bans WHERE status IN ('hidden', 'awaiting_evidence', 'disputed', 'lifted')
    """)
    op.create_index('ix_bans_status', 'bans', ['status'])
    op.create_index('ix_ban_status_history_ban_id', 'ban_status_history', ['ban_id'])
    op.drop_column('bans', 'evidence_requested_at')


# ============================================================
def downgrade() -> None:
    op.add_column('bans', sa.Column('evidence_requested_at', sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE bans SET evidence_requested_at = status_changed_at WHERE status IN ('awaiting_evidence', 'disputed')")
    op.drop_table('ban_status_history')
    op.drop_index('ix_bans_status', table_name='bans')
    op.drop_column('bans', 'status_changed_at')
    op.drop_column('bans', 'status')
