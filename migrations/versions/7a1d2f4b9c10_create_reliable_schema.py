"""Create the application schema.

Revision ID: 7a1d2f4b9c10
Revises: ef558bb67301
"""

from alembic import op
import sqlalchemy as sa

revision = "7a1d2f4b9c10"
down_revision = "ef558bb67301"
branch_labels = None
depends_on = None


def _create_clean_schema() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("username", sa.String(50), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_table(
        "query_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("session_id", sa.String(64)),
        sa.Column("username", sa.String(50)),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("query_type", sa.String(20)),
        sa.Column("answer", sa.Text()),
        sa.Column("confidence_score", sa.Float()),
        sa.Column("confidence_label", sa.String(10)),
        sa.Column("latency_ms", sa.Integer()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("ix_query_log_session_id", "query_log", ["session_id"])
    op.create_index("ix_query_log_username", "query_log", ["username"])
    op.create_table(
        "stock_cache",
        sa.Column("symbol", sa.String(20), primary_key=True),
        sa.Column("data", sa.JSON()),
        sa.Column("fetched_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime()),
    )
    op.create_table(
        "ranking_runs",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("as_of_date", sa.Date()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("algorithm_version", sa.String(20), nullable=False),
        sa.Column("universe_size", sa.Integer(), server_default="0"),
        sa.Column("result_count", sa.Integer(), server_default="0"),
        sa.Column("failure_count", sa.Integer(), server_default="0"),
        sa.Column("started_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime()),
    )
    op.create_index("ix_ranking_runs_run_date", "ranking_runs", ["run_date"])
    op.create_index("ix_ranking_runs_status", "ranking_runs", ["status"])
    op.create_table(
        "stock_rankings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("ranking_runs.run_id"), nullable=False),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("combined_score", sa.Float()),
        sa.Column("mag_norm", sa.Float()),
        sa.Column("trend_norm", sa.Float()),
        sa.Column("mag_score", sa.Float()),
        sa.Column("mag_bias", sa.String(20)),
        sa.Column("mag_p_abs2", sa.Float()),
        sa.Column("mag_p_abs3", sa.Float()),
        sa.Column("mag_mean_abs", sa.Float()),
        sa.Column("trend_score", sa.Float()),
        sa.Column("trend_direction", sa.String(10)),
        sa.Column("avg_r2", sa.Float()),
        sa.Column("avg_ha_score", sa.Float()),
        sa.Column("total_days", sa.Integer()),
        sa.Column("up_days", sa.Integer()),
        sa.Column("down_days", sa.Integer()),
        sa.Column("ranked_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.UniqueConstraint("run_id", "symbol", name="uq_ranking_run_symbol"),
    )
    op.create_index("ix_stock_rankings_run_id", "stock_rankings", ["run_id"])
    op.create_index("ix_stock_rankings_symbol", "stock_rankings", ["symbol"])
    op.create_index("ix_stock_rankings_run_date", "stock_rankings", ["run_date"])


def upgrade() -> None:
    """Create a clean schema or safely upgrade the legacy create_all schema."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "users" not in tables:
        _create_clean_schema()
        return

    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "is_admin" not in user_columns:
        op.add_column(
            "users",
            sa.Column("is_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        )

    if "ranking_runs" not in tables:
        op.create_table(
            "ranking_runs",
            sa.Column("run_id", sa.String(36), primary_key=True),
            sa.Column("run_date", sa.Date(), nullable=False),
            sa.Column("as_of_date", sa.Date()),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("algorithm_version", sa.String(20), nullable=False),
            sa.Column("universe_size", sa.Integer(), server_default="0"),
            sa.Column("result_count", sa.Integer(), server_default="0"),
            sa.Column("failure_count", sa.Integer(), server_default="0"),
            sa.Column("started_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("completed_at", sa.DateTime()),
        )
        op.create_index("ix_ranking_runs_run_date", "ranking_runs", ["run_date"])
        op.create_index("ix_ranking_runs_status", "ranking_runs", ["status"])

    ranking_columns = {column["name"]: column for column in inspector.get_columns("stock_rankings")}
    if "run_id" not in ranking_columns:
        op.add_column("stock_rankings", sa.Column("run_id", sa.String(36), nullable=True))
        op.execute(sa.text("""
            INSERT INTO ranking_runs
                (run_id, run_date, as_of_date, status, algorithm_version,
                 universe_size, result_count, failure_count, started_at, completed_at)
            SELECT
                'legacy-' || replace(run_date, '-', ''), run_date::date, run_date::date,
                'complete', 'legacy', count(*), count(*), 0,
                min(ranked_at), max(ranked_at)
            FROM stock_rankings
            WHERE run_date IS NOT NULL
            GROUP BY run_date
            ON CONFLICT (run_id) DO NOTHING
        """))
        op.execute(sa.text("""
            UPDATE stock_rankings
            SET run_id = 'legacy-' || replace(run_date, '-', '')
            WHERE run_id IS NULL AND run_date IS NOT NULL
        """))
        op.alter_column("stock_rankings", "run_id", nullable=False)
        op.create_foreign_key(
            "fk_stock_rankings_run_id", "stock_rankings", "ranking_runs",
            ["run_id"], ["run_id"], ondelete="CASCADE",
        )
        op.create_unique_constraint(
            "uq_ranking_run_symbol", "stock_rankings", ["run_id", "symbol"]
        )
        op.create_index("ix_stock_rankings_run_id", "stock_rankings", ["run_id"])

    run_date_type = ranking_columns["run_date"]["type"]
    if isinstance(run_date_type, (sa.String, sa.VARCHAR)):
        op.alter_column(
            "stock_rankings", "run_date", existing_type=run_date_type,
            type_=sa.Date(), postgresql_using="run_date::date", nullable=False,
        )


def downgrade() -> None:
    op.drop_table("stock_rankings")
    op.drop_table("ranking_runs")
    op.drop_table("stock_cache")
    op.drop_table("query_log")
    op.drop_table("users")
