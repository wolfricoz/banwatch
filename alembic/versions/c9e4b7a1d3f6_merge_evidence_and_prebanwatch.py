"""Bring the evidence status and the pre-BanWatch revisions back together

Both were made after f1b7c4d9e2a6 on their own branch and don't depend on each other: f1a7c3e9b2d5 changes proof, the other
two change bans and ban_suppressions. A database that already has one side gets the other. Changes nothing itself.

Revision ID: c9e4b7a1d3f6
Revises: f1a7c3e9b2d5, b5d9f2a7c3e8
Create Date: 2026-12-31 13:00:00.000000

"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = 'c9e4b7a1d3f6'
down_revision: Union[str, Sequence[str], None] = ('f1a7c3e9b2d5', 'b5d9f2a7c3e8')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


# ============================================================
def downgrade() -> None:
    pass
