"""Create isolated synthetic analytics tables.

Revision ID: 20261209_0003
Revises: 20261209_0002
"""
from __future__ import annotations
from alembic import op
import sqlalchemy as sa

revision = "20261209_0003"
down_revision = "20261209_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analytics_demo_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("pincode", sa.String(6), nullable=False),
        sa.Column("issue_type", sa.Text(), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.Column("completed", sa.Integer(), nullable=False),
        sa.Column("cancelled", sa.Integer(), nullable=False),
        sa.Column("active", sa.Integer(), nullable=False),
        sa.Column("average_response_seconds", sa.Numeric(12, 2), nullable=False),
        sa.Column("average_completion_seconds", sa.Numeric(12, 2), nullable=False),
        sa.PrimaryKeyConstraint("day", "pincode", "issue_type"),
        sa.CheckConstraint("request_count >= 0 AND completed >= 0 AND cancelled >= 0 AND active >= 0"),
        sa.CheckConstraint("completed + cancelled + active = request_count"),
        sa.CheckConstraint("length(pincode) = 6 AND pincode >= '100000' AND pincode <= '999999'"),
        sa.CheckConstraint("issue_type IN ('Battery','Tyre','Towing','Lockout')"),
    )
    op.create_index("idx_analytics_demo_daily_pincode_issue_day", "analytics_demo_daily", ["pincode", "issue_type", "day"])
    op.create_table(
        "analytics_demo_partner_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("partner_id", sa.Text(), nullable=False),
        sa.Column("partner_name", sa.Text(), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("active_assignments", sa.Integer(), nullable=False),
        sa.Column("attributed_requests", sa.Integer(), nullable=False),
        sa.Column("completed_requests", sa.Integer(), nullable=False),
        sa.Column("utilisation_percent", sa.Numeric(5, 2), nullable=False),
        sa.PrimaryKeyConstraint("day", "partner_id"),
        sa.CheckConstraint("capacity >= 1 AND active_assignments >= 0 AND attributed_requests >= 0 AND completed_requests >= 0"),
        sa.CheckConstraint("utilisation_percent >= 0 AND utilisation_percent <= 100"),
    )


def downgrade() -> None:
    op.drop_table("analytics_demo_partner_daily")
    op.drop_index("idx_analytics_demo_daily_pincode_issue_day", table_name="analytics_demo_daily")
    op.drop_table("analytics_demo_daily")
