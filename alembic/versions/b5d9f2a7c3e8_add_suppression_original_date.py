"""Keep the original date of a ban that its server's pre-BanWatch opt-out removed

ban_suppressions.original_created_at holds the removed ban's bans.created_at, so the ban gets it back when the server opts
in again and the sweep imports it (classes/ban/prebanwatch.py). Null for every other removal.

Revision ID: b5d9f2a7c3e8
Revises: a4c8e1f6b2d7
Create Date: 2026-12-25 16:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b5d9f2a7c3e8'
down_revision: Union[str, None] = 'a4c8e1f6b2d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('ban_suppressions', sa.Column('original_created_at', sa.DateTime(timezone=True), nullable=True))


# ============================================================
def downgrade() -> None:
    # The code before this revision would read a returning row as a suppressed ban and never import it.
    op.execute("DELETE FROM ban_suppressions WHERE reason_code = 'returning'")
    op.drop_column('ban_suppressions', 'original_created_at')
