"""Add minor_status to Bans table

Minors policy (compliance/04-dpia.md, risk 5.6): "age" marks an age ban, "serious" a minor's serious-harm conduct
record. Existing bans whose reason is the catalogue's age reason are marked "age" here, so they get the 2-year
period and staff-only evidence from the start.

Revision ID: a8d3f6c1e5b2
Revises: f2c8a6e4b9d1
Create Date: 2026-11-29 23:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a8d3f6c1e5b2'
down_revision: Union[str, None] = 'f2c8a6e4b9d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen copy of resources/bans/BanCheckVariables.AGE_REASON as of this revision; a test checks they match.
AGE_REASON = ("Member provided inaccurate or false information regarding their age, violating server or platform "
              "policies.")

bans = sa.table('bans', sa.column('reason', sa.String), sa.column('minor_status', sa.String))


def upgrade() -> None:
    op.add_column('bans', sa.Column('minor_status', sa.String(length=32), nullable=True))
    op.execute(bans.update().where(bans.c.reason == AGE_REASON).values(minor_status='age'))


# ============================================================
def downgrade() -> None:
    op.drop_column('bans', 'minor_status')
