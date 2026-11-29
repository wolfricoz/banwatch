"""Add approved_by and approved_at to Bans table

Records who took a ban out of the review queue and when (compliance/04-dpia.md, action 2). Existing rows
stay NULL: who approved them was never recorded, and inventing a value would make the trail misleading.

Revision ID: c3f1a9e2b7d4
Revises: 1b18c6d995cc
Create Date: 2026-11-29 16:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c3f1a9e2b7d4'
down_revision: Union[str, None] = '1b18c6d995cc'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bans', sa.Column('approved_by', sa.String(length=1024), nullable=True))
    op.add_column('bans', sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True))


# ============================================================
def downgrade() -> None:
    op.drop_column('bans', 'approved_at')
    op.drop_column('bans', 'approved_by')
