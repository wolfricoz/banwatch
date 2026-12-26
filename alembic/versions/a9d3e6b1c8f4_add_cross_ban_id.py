"""Add bans.cross_ban_id: the ban a cross-ban was made from

NULL for a ban that is not a cross-ban, and for a cross-ban whose original is not known. Existing cross-bans stay NULL:
most were stored as "Ban hidden: Cross ban", which no longer says where they came from.

Not a foreign key: an automatic cross-ban is recorded before a moderator has decided on the original, so the original may
have no row yet, and it can be deleted before its cross-bans.

Revision ID: a9d3e6b1c8f4
Revises: f1a7c3e9b2d5
Create Date: 2026-12-25 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a9d3e6b1c8f4'
down_revision: Union[str, None] = 'f1a7c3e9b2d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bans', sa.Column('cross_ban_id', sa.BigInteger(), nullable=True))
    op.create_index('ix_bans_cross_ban_id', 'bans', ['cross_ban_id'])


# ============================================================
def downgrade() -> None:
    op.drop_index('ix_bans_cross_ban_id', table_name='bans')
    op.drop_column('bans', 'cross_ban_id')
