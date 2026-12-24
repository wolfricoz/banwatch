"""Add the evidence status, who decided on it, and where Discord holds its copies

proof.status: pending, public, confidential, hidden or removal (database/transactions/ProofTransactions.py). Evidence
from before this revision was already visible to every server that could see the ban, so it becomes "public"; only new
evidence waits for approval. The column's default is "pending", so a row added without a status is not shared.

The other columns are nullable and stay empty for existing evidence. No rows are inserted: the lagging sequences of
the converted tables do not affect this revision.

Revision ID: f1a7c3e9b2d5
Revises: f1b7c4d9e2a6
Create Date: 2026-12-24 21:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f1a7c3e9b2d5'
down_revision: Union[str, None] = 'f1b7c4d9e2a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ('submitted_by', sa.BigInteger()),
    ('reviewed_by', sa.BigInteger()),
    ('reviewed_at', sa.DateTime(timezone=True)),
    ('removal_requested_by', sa.BigInteger()),
    ('removal_requested_at', sa.DateTime(timezone=True)),
    ('stored_message_id', sa.BigInteger()),
    ('review_message_id', sa.BigInteger()),
    ('thread_messages', sa.Text()),
)


def upgrade() -> None:
    # Added as "public", which fills the existing rows, then switched to "pending" for everything that follows.
    op.add_column('proof', sa.Column('status', sa.String(16), nullable=False, server_default='public'))
    op.alter_column('proof', 'status', existing_type=sa.String(16), existing_nullable=False, server_default='pending')
    for name, column_type in COLUMNS:
        op.add_column('proof', sa.Column(name, column_type, nullable=True))


# ============================================================
def downgrade() -> None:
    # The code before this revision shows all evidence of a shared ban, so evidence that was never cleared for other
    # servers would become visible. Remove or review it before downgrading.
    for name, _ in reversed(COLUMNS):
        op.drop_column('proof', name)
    op.drop_column('proof', 'status')
