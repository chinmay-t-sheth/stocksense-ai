"""Add fundamentals, job_runs and chat_log.

Additive only. Tables used by earlier versions (users, query_log, stock_cache)
are intentionally left in place so no existing data is lost.

Revision ID: b3c9e1a7d210
Revises: 7a1d2f4b9c10
"""

from alembic import op
import sqlalchemy as sa

revision = "b3c9e1a7d210"
down_revision = "7a1d2f4b9c10"
branch_labels = None
depends_on = None

_NUMERIC = ("price", "market_cap", "pe", "pb", "roe", "roce", "revenue_growth",
            "dividend_yield", "debt_to_equity", "week52_high", "week52_low")


def upgrade() -> None:
    op.create_table(
        "fundamentals",
        sa.Column("symbol", sa.String(20), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("sector", sa.String(100)),
        sa.Column("industry", sa.String(100)),
        sa.Column("summary", sa.Text()),
        *[sa.Column(name, sa.Float()) for name in _NUMERIC],
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("ratios_fetched_at", sa.DateTime()),
        sa.Column("ratios_basis", sa.String(20)),
    )

    op.create_table(
        "job_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(30), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("detail", sa.Text()),
    )
    op.create_index("ix_job_runs_name", "job_runs", ["name"])
    op.create_index(
        "uq_job_runs_running", "job_runs", ["name"], unique=True,
        sqlite_where=sa.text("status = 'running'"),
        postgresql_where=sa.text("status = 'running'"),
    )

    op.create_table(
        "chat_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("request_id", sa.String(32), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("intent", sa.String(20)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("verification", sa.String(20)),
        sa.Column("cached", sa.Boolean(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_chat_log_created_at", "chat_log", ["created_at"])


def downgrade() -> None:
    op.drop_table("chat_log")
    op.drop_table("job_runs")
    op.drop_table("fundamentals")
