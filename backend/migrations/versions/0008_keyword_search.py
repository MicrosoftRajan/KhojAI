"""keyword search: a generated text-search column on chunks

The column is computed by PostgreSQL from ``content``, so no role can write it and the existing
row-level security and grants cover it. Devanagari digits become Latin ones, punctuation becomes
a space and invisible joiners disappear. ``1,00,000`` is then always the phrase ``1 00 000``, and
a date is the same phrase with any separator. ``simple`` is used because PostgreSQL's ``hindi``
configuration cuts words wrongly.

There is no GIN index on purpose: the match operator is not leakproof, so PostgreSQL would not
use one under row-level security.

Adding the column rewrites the table and blocks it meanwhile: run it before there is much data.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_DIGITS = "०१२३४५६७८९"
_PUNCTUATION = "-/.,_:;()[]{}<>|\\+*=~&@#%\"।॥''"  # '' is one escaped quote
_SPACES = " " * (len(_PUNCTUATION) - 1)
SEARCH_VECTOR = (
    "to_tsvector('simple'::regconfig, translate(content, "
    f"'{_DIGITS}{_PUNCTUATION}' || chr(8204) || chr(8205), '0123456789{_SPACES}'))"
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE document_chunks ADD COLUMN search_vector tsvector "
        f"GENERATED ALWAYS AS ({SEARCH_VECTOR}) STORED"
    )


def downgrade() -> None:
    op.drop_column("document_chunks", "search_vector")
