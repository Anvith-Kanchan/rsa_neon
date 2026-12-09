"""Initial PostgreSQL schema with pgvector, transactional outbox, and knowledge chunks.

Revision ID: 20261209_0001
Revises: None
Create Date: 2026-12-09 00:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261209_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    op.create_table(
        "policies",
        sa.Column("policy_id", sa.Text(), primary_key=True),
        sa.Column("holder_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("has_rsa_coverage", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.CheckConstraint("status IN ('ACTIVE', 'EXPIRED', 'CANCELLED')", name="ck_policies_status"),
    )

    op.create_table(
        "service_partners",
        sa.Column("partner_id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("contact_phone", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'ACTIVE'")),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.CheckConstraint("status IN ('ACTIVE', 'INACTIVE')", name="ck_service_partners_status"),
        sa.CheckConstraint("capacity >= 1", name="ck_service_partners_capacity"),
    )

    op.create_table(
        "partner_pincodes",
        sa.Column(
            "partner_id",
            sa.Text(),
            sa.ForeignKey("service_partners.partner_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("pincode", sa.String(length=6), primary_key=True),
    )
    op.create_index("idx_partner_pincodes_pincode", "partner_pincodes", ["pincode", "partner_id"])

    op.create_table(
        "partner_services",
        sa.Column(
            "partner_id",
            sa.Text(),
            sa.ForeignKey("service_partners.partner_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("service_type", sa.Text(), primary_key=True),
        sa.CheckConstraint(
            "service_type IN ('Battery', 'Tyre', 'Towing', 'Lockout')",
            name="ck_partner_services_type",
        ),
    )
    op.create_index("idx_partner_services_type", "partner_services", ["service_type", "partner_id"])

    op.create_table(
        "assistance_requests",
        sa.Column("request_id", sa.Text(), primary_key=True),
        sa.Column("policy_id", sa.Text(), sa.ForeignKey("policies.policy_id"), nullable=False),
        sa.Column("vehicle_registration", sa.Text(), nullable=False),
        sa.Column("contact_name", sa.Text(), nullable=False),
        sa.Column("contact_phone", sa.Text(), nullable=False),
        sa.Column("issue_type", sa.Text(), nullable=False),
        sa.Column("pincode", sa.String(length=6), nullable=False),
        sa.Column("location_note", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "assigned_partner_id",
            sa.Text(),
            sa.ForeignKey("service_partners.partner_id"),
            nullable=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "issue_type IN ('Battery', 'Tyre', 'Towing', 'Lockout')",
            name="ck_requests_issue_type",
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')",
            name="ck_requests_status",
        ),
    )
    op.create_index("idx_requests_policy_created", "assistance_requests", ["policy_id", sa.text("created_at DESC")])
    op.create_index("idx_requests_status_created", "assistance_requests", ["status", sa.text("created_at DESC")])
    op.create_index("idx_requests_partner_status", "assistance_requests", ["assigned_partner_id", "status"])
    op.create_index("idx_requests_pincode_issue_status", "assistance_requests", ["pincode", "issue_type", "status"])

    op.create_table(
        "request_status_history",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "request_id",
            sa.Text(),
            sa.ForeignKey("assistance_requests.request_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("previous_status", sa.Text(), nullable=True),
        sa.Column("new_status", sa.Text(), nullable=False),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "previous_status IS NULL OR previous_status IN "
            "('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')",
            name="ck_history_prev_status",
        ),
        sa.CheckConstraint(
            "new_status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')",
            name="ck_history_new_status",
        ),
    )
    op.create_index("idx_history_request_id", "request_status_history", ["request_id", "id"])

    op.create_table(
        "idempotency_keys",
        sa.Column("idempotency_key", sa.Text(), primary_key=True),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column(
            "request_id",
            sa.Text(),
            sa.ForeignKey("assistance_requests.request_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "event_outbox",
        sa.Column("event_id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("aggregate_type", sa.Text(), nullable=False),
        sa.Column("aggregate_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("stream_message_id", sa.Text(), nullable=True),
    )
    op.execute(
        "CREATE INDEX idx_outbox_unpublished_due "
        "ON event_outbox (next_attempt_at ASC, created_at ASC) "
        "WHERE published_at IS NULL;"
    )
    op.create_index("idx_outbox_aggregate", "event_outbox", ["aggregate_type", "aggregate_id"])

    op.create_table(
        "processed_events",
        sa.Column("event_id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("consumer_name", sa.Text(), primary_key=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )

    # Immutable initial schema: all vectors are 384-dimensional. A dimension change
    # requires a dedicated migration and a complete re-embedding operation.
    op.execute(
        """
        CREATE TABLE knowledge_chunks (
            id UUID PRIMARY KEY,
            source_type TEXT NOT NULL,
            source_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            content_hash TEXT NOT NULL,
            embedding vector(384) NOT NULL,
            embedding_model TEXT NOT NULL,
            source_version INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT ck_knowledge_source_type CHECK (
                source_type IN ('INCIDENT', 'SOP', 'TROUBLESHOOTING', 'GUIDELINE')
            ),
            CONSTRAINT ck_knowledge_chunk_index CHECK (chunk_index >= 0),
            CONSTRAINT uq_knowledge_source_chunk UNIQUE (source_type, source_id, chunk_index)
        );
        """
    )
    op.create_index("idx_knowledge_source", "knowledge_chunks", ["source_type", "source_id"])
    op.create_index(
        "idx_knowledge_metadata_gin",
        "knowledge_chunks",
        ["metadata"],
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_table("knowledge_chunks")
    op.drop_table("processed_events")
    op.drop_table("event_outbox")
    op.drop_table("idempotency_keys")
    op.drop_table("request_status_history")
    op.drop_table("assistance_requests")
    op.drop_table("partner_services")
    op.drop_table("partner_pincodes")
    op.drop_table("service_partners")
    op.drop_table("policies")
