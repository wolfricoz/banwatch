"""Seed the conviction terms into flagged_terms with the "redact" action

compliance/04-dpia.md, action 6. These used to be hardcoded as ILIKE '%pedo%', '%groom%' and '%convicted%' in
BanTransactions.get_criminal_bans, used only by the daily redaction. As flagged terms they are applied when a
ban comes in (a match goes to staff review before broadcast), staff can manage them with /checklist, and word
boundaries stop matches on words such as "torpedo" and "bridegroom".

A terms row that already exists (same text) is left as it is, including its active flag.

On PostgreSQL the id sequence is moved past max(id) before inserting. The production database was converted from
MySQL, and its flagged_terms sequence lagged behind the existing rows, so the first release failed with a duplicate
id (2026-12-05).

Revision ID: d7e2b4c9a1f3
Revises: c3f1a9e2b7d4
Create Date: 2026-11-29 18:00:00.000000

"""
import re
from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd7e2b4c9a1f3'
down_revision: Union[str, None] = 'c3f1a9e2b7d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen copy of resources/bans/BanCheckVariables.CONVICTION_TERMS as of this revision. A migration must not
# import app code, which changes later; tests/test_modules/test_conviction_terms.py checks the two match.
CONVICTION_TERMS = (
    r"\bpa?edo(?:s|philes?|philia)?\b",
    r"\bgroom(?:ed|er|ers|ing)?\b",
    r"\bconvict(?:ed|ion|ions)?\b",
)

flagged_terms = sa.table(
    'flagged_terms',
    sa.column('term', sa.String),
    sa.column('action', sa.String),
    sa.column('regex', sa.Boolean),
    sa.column('active', sa.Boolean),
    sa.column('created_at', sa.DateTime(timezone=True)),
    sa.column('updated_at', sa.DateTime(timezone=True)),
)


def sync_id_sequence(connection) -> None:
    """PostgreSQL only: make the next id for flagged_terms max(id) + 1, so inserts can't hit an existing id."""
    if connection.dialect.name != 'postgresql':
        return
    seq = connection.execute(sa.text("SELECT pg_get_serial_sequence('flagged_terms', 'id')")).scalar()
    if seq is None:
        # A sequence the column uses without owning it (as a converted database can have): read it from the default.
        default = connection.execute(sa.text(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'flagged_terms' AND column_name = 'id'")).scalar()
        match = re.search(r"nextval\('([^']+)'", default or '')
        seq = match.group(1) if match else None
    if seq is None:
        return
    connection.execute(
        sa.text("SELECT setval(CAST(:seq AS regclass), (SELECT COALESCE(MAX(id), 0) + 1 FROM flagged_terms), false)"),
        {'seq': seq})


def upgrade() -> None:
    connection = op.get_bind()
    existing = {row[0] for row in connection.execute(sa.select(flagged_terms.c.term))}
    now = datetime.now(tz=timezone.utc)
    rows = [{'term': term, 'action': 'redact', 'regex': True, 'active': True, 'created_at': now, 'updated_at': now}
            for term in CONVICTION_TERMS if term not in existing]
    if rows:
        sync_id_sequence(connection)
        op.bulk_insert(flagged_terms, rows)


# ============================================================
def downgrade() -> None:
    op.execute(flagged_terms.delete().where(
        sa.and_(flagged_terms.c.action == 'redact', flagged_terms.c.term.in_(CONVICTION_TERMS))))
