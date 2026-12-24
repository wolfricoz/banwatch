"""Add the evidence request times to bans and ban_reports

bans.evidence_requested_at: when an evidence request (after a /appeal report, or "Inform Server") hid the ban. The 90
days a hidden ban is kept then count from here. Existing hidden bans stay NULL and keep counting from created_at.

ban_reports.request_sent_at: when the request reached the server. NULL while a report waits for evidence means it could
not be delivered. ban_reports.status gets two more values, "waiting" and "review"; the column itself does not change.

Two nullable columns, no rows inserted: the lagging sequences of the converted tables do not affect this revision.

Revision ID: c6f3a8d1e7b4
Revises: b4e7d2a9c6f1
Create Date: 2026-12-23 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c6f3a8d1e7b4'
down_revision: Union[str, None] = 'b4e7d2a9c6f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('bans', sa.Column('evidence_requested_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('ban_reports', sa.Column('request_sent_at', sa.DateTime(timezone=True), nullable=True))


# ============================================================
def downgrade() -> None:
    op.drop_column('ban_reports', 'request_sent_at')
    op.drop_column('bans', 'evidence_requested_at')
