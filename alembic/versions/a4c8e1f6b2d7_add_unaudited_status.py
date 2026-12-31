"""Give pre-BanWatch bans that never went through the ban checker the status unaudited

Before the checker was used for imports, a server's existing bans were stored as approved without being checked. They are
the approved bans without a broadcast message and without an approver; everything the checker or a person let through
since has one of the two. They stay visible to other servers, as they were. /staff audit_bans runs them through the
checker, which gives them their real status.

A hidden or lifted ban keeps its status. Its history row from the previous revision says it was approved before; where
that approval was one of these, the row now says unaudited, so making the ban visible again doesn't call it approved.

Only updates existing rows, so lagging id sequences don't matter. No column changes: the statuses are plain strings.

Revision ID: a4c8e1f6b2d7
Revises: f1b7c4d9e2a6
Create Date: 2026-12-25 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a4c8e1f6b2d7'
down_revision: Union[str, None] = 'f1b7c4d9e2a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE bans SET status = 'unaudited' "
               "WHERE status = 'approved' AND message IS NULL AND approved_by IS NULL")
    op.execute("UPDATE ban_status_history SET old_status = 'unaudited' "
               "WHERE old_status = 'approved' AND source = 'migration' AND EXISTS ("
               "SELECT 1 FROM bans WHERE bans.ban_id = ban_status_history.ban_id "
               "AND bans.message IS NULL AND bans.approved_by IS NULL)")


# ============================================================
def downgrade() -> None:
    op.execute("UPDATE bans SET status = 'approved' WHERE status = 'unaudited'")
    for column in ('old_status', 'new_status'):
        op.execute(f"UPDATE ban_status_history SET {column} = 'approved' WHERE {column} = 'unaudited'")
