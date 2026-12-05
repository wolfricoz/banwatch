"""Add the staff_channel_messages table

Records Banwatch's posts about a ban in its review-queue and denied channels, so they can be deleted together
with the ban record (compliance/04-dpia.md, action 8). Posts from before this revision are not recorded; the
scheduled review-queue purge removes those.

Revision ID: e5a9c3d7f2b1
Revises: d7e2b4c9a1f3
Create Date: 2026-11-29 20:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e5a9c3d7f2b1'
down_revision: Union[str, None] = 'd7e2b4c9a1f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'staff_channel_messages',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('ban_id', sa.BigInteger(), nullable=False),
        sa.Column('channel_id', sa.BigInteger(), nullable=False),
        sa.Column('message_id', sa.BigInteger(), nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_staff_channel_messages_ban_id', 'staff_channel_messages', ['ban_id'])


# ============================================================
def downgrade() -> None:
    op.drop_index('ix_staff_channel_messages_ban_id', table_name='staff_channel_messages')
    op.drop_table('staff_channel_messages')
