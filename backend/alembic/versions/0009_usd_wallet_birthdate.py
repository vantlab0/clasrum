"""USD wallet pool + user birth_date (18+ registration gate).

Adds ``wallets.balance_usd_cents`` (USD minor units, parallel to the NGN
``balance_kobo`` pool; live billing prefers USD when it covers a minute)
and ``users.birth_date`` (nullable for pre-existing/social accounts;
required + age-validated on new email/password registrations).

Revision ID: 0009_usd_wallet_birthdate
Revises: 0008_lesson_content_tokens
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_usd_wallet_birthdate"
down_revision: Union[str, None] = "0008_lesson_content_tokens"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set[str]:
    insp = sa.inspect(op.get_bind())
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if "balance_usd_cents" not in _columns("wallets"):
        op.add_column(
            "wallets",
            sa.Column("balance_usd_cents", sa.BigInteger, nullable=False, server_default="0"),
        )
    if "birth_date" not in _columns("users"):
        op.add_column("users", sa.Column("birth_date", sa.Date, nullable=True))


def downgrade() -> None:
    if "birth_date" in _columns("users"):
        op.drop_column("users", "birth_date")
    if "balance_usd_cents" in _columns("wallets"):
        op.drop_column("wallets", "balance_usd_cents")
