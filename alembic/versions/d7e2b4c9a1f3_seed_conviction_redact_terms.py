"""Seed the conviction terms into flagged_terms with the "redact" action

compliance/04-dpia.md, action 6. These used to be hardcoded as ILIKE '%pedo%', '%groom%' and '%convicted%' in
BanTransactions.get_criminal_bans, used only by the daily redaction. As flagged terms they are applied when a
ban comes in (a match goes to staff review before broadcast), staff can manage them with /checklist, and word
boundaries stop matches on words such as "torpedo" and "bridegroom".

A terms row that already exists (same text) is left as it is, including its active flag.

Revision ID: d7e2b4c9a1f3
Revises: c3f1a9e2b7d4
Create Date: 2026-11-29 18:00:00.000000

"""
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


def upgrade() -> None:
    connection = op.get_bind()
    existing = {row[0] for row in connection.execute(sa.select(flagged_terms.c.term))}
    now = datetime.now(tz=timezone.utc)
    rows = [{'term': term, 'action': 'redact', 'regex': True, 'active': True, 'created_at': now, 'updated_at': now}
            for term in CONVICTION_TERMS if term not in existing]
    if rows:
        op.bulk_insert(flagged_terms, rows)


# ============================================================
def downgrade() -> None:
    op.execute(flagged_terms.delete().where(
        sa.and_(flagged_terms.c.action == 'redact', flagged_terms.c.term.in_(CONVICTION_TERMS))))
