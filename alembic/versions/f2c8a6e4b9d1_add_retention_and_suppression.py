"""Add ban renewal columns and the ban_suppressions table

compliance/04-dpia.md, action 12. A verified ban's retention can be renewed once (renewed_at/by/reason). A ban
removed by expiry or erasure gets a ban_suppressions row so the two-hourly sweep does not re-import it while the
ban still stands on Discord; the row is cleared when the ban is lifted.

Revision ID: f2c8a6e4b9d1
Revises: e5a9c3d7f2b1
Create Date: 2026-11-29 22:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f2c8a6e4b9d1'
down_revision: Union[str, None] = 'e5a9c3d7f2b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bans', sa.Column('renewed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('bans', sa.Column('renewed_by', sa.String(length=1024), nullable=True))
    op.add_column('bans', sa.Column('renewal_reason', sa.String(length=1024), nullable=True))
    op.create_table(
        'ban_suppressions',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('ban_id', sa.BigInteger(), nullable=False, unique=True),
        sa.Column('guild_id', sa.BigInteger(), nullable=False),
        sa.Column('reason_code', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_ban_suppressions_guild_id', 'ban_suppressions', ['guild_id'])


# ============================================================
def downgrade() -> None:
    op.drop_index('ix_ban_suppressions_guild_id', table_name='ban_suppressions')
    op.drop_table('ban_suppressions')
    op.drop_column('bans', 'renewal_reason')
    op.drop_column('bans', 'renewed_by')
    op.drop_column('bans', 'renewed_at')
