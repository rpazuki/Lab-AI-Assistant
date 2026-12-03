"""A ceiling on requests to each site in any rolling hour.

Revision: 0019_site_hourly_cap
Revises: 0018_answer_sources
Created: 2026-12-03

Adds ``rate_budgets.hour_counts``: the requests a budget granted in the last
hour, as ``[minute, count]`` pairs, so a site's hourly cap is shared by every
worker the way its pace already is.

Conditional for the reason ``0002`` gives (F14): ``0001_initial`` builds from the
live ``MetaData`` with ``checkfirst=True``, so a database created today already
has the column.

Data migration notes: existing budgets start with an empty hour, so each site may
take up to its cap in the first hour after the upgrade.

Rollback notes: ``downgrade`` drops the column. Sites keep their pace and rests;
only the hourly ceiling is lost.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019_site_hourly_cap"
down_revision = "0018_answer_sources"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "hour_counts" not in _columns("rate_budgets"):
        op.add_column(
            "rate_budgets",
            sa.Column(
                "hour_counts",
                JSONB().with_variant(sa.JSON(), "sqlite"),
                nullable=False,
                server_default=sa.text("'[]'"),
            ),
        )


def downgrade() -> None:
    if "hour_counts" in _columns("rate_budgets"):
        op.drop_column("rate_budgets", "hour_counts")
