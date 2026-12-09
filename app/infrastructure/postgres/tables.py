from __future__ import annotations

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

policies = sa.Table(
    "policies",
    metadata,
    sa.Column("policy_id", sa.Text(), primary_key=True),
    sa.Column("holder_name", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("has_rsa_coverage", sa.Boolean(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

service_partners = sa.Table(
    "service_partners",
    metadata,
    sa.Column("partner_id", sa.Text(), primary_key=True),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("contact_phone", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("capacity", sa.Integer(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

partner_pincodes = sa.Table(
    "partner_pincodes",
    metadata,
    sa.Column("partner_id", sa.Text(), sa.ForeignKey("service_partners.partner_id", ondelete="CASCADE"), primary_key=True),
    sa.Column("pincode", sa.String(length=6), primary_key=True),
)

partner_services = sa.Table(
    "partner_services",
    metadata,
    sa.Column("partner_id", sa.Text(), sa.ForeignKey("service_partners.partner_id", ondelete="CASCADE"), primary_key=True),
    sa.Column("service_type", sa.Text(), primary_key=True),
)

assistance_requests = sa.Table(
    "assistance_requests",
    metadata,
    sa.Column("request_id", sa.Text(), primary_key=True),
    sa.Column("policy_id", sa.Text(), sa.ForeignKey("policies.policy_id"), nullable=False),
    sa.Column("vehicle_registration", sa.Text(), nullable=False),
    sa.Column("contact_name", sa.Text(), nullable=False),
    sa.Column("contact_phone", sa.Text(), nullable=False),
    sa.Column("issue_type", sa.Text(), nullable=False),
    sa.Column("pincode", sa.String(length=6), nullable=False),
    sa.Column("location_note", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("assigned_partner_id", sa.Text(), sa.ForeignKey("service_partners.partner_id"), nullable=True),
    sa.Column("version", sa.Integer(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

request_status_history = sa.Table(
    "request_status_history",
    metadata,
    sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
    sa.Column("request_id", sa.Text(), sa.ForeignKey("assistance_requests.request_id", ondelete="CASCADE"), nullable=False),
    sa.Column("previous_status", sa.Text(), nullable=True),
    sa.Column("new_status", sa.Text(), nullable=False),
    sa.Column("changed_by", sa.Text(), nullable=False),
    sa.Column("note", sa.Text(), nullable=False),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
)

idempotency_keys = sa.Table(
    "idempotency_keys",
    metadata,
    sa.Column("idempotency_key", sa.Text(), primary_key=True),
    sa.Column("request_hash", sa.Text(), nullable=False),
    sa.Column("request_id", sa.Text(), sa.ForeignKey("assistance_requests.request_id", ondelete="CASCADE"), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

event_outbox = sa.Table(
    "event_outbox",
    metadata,
    sa.Column("event_id", postgresql.UUID(as_uuid=False), primary_key=True),
    sa.Column("aggregate_type", sa.Text(), nullable=False),
    sa.Column("aggregate_id", sa.Text(), nullable=False),
    sa.Column("event_type", sa.Text(), nullable=False),
    sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.Column("last_error", sa.Text(), nullable=True),
    sa.Column("stream_message_id", sa.Text(), nullable=True),
    sa.Column("lease_owner", sa.Text(), nullable=True),
    sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
)

processed_events = sa.Table(
    "processed_events",
    metadata,
    sa.Column("event_id", postgresql.UUID(as_uuid=False), primary_key=True),
    sa.Column("consumer_name", sa.Text(), primary_key=True),
    sa.Column("event_type", sa.Text(), nullable=False),
    sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
)

knowledge_chunks = sa.Table(
    "knowledge_chunks",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
    sa.Column("source_type", sa.Text(), nullable=False),
    sa.Column("source_id", sa.Text(), nullable=False),
    sa.Column("chunk_index", sa.Integer(), nullable=False),
    sa.Column("title", sa.Text(), nullable=False),
    sa.Column("content", sa.Text(), nullable=False),
    sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("content_hash", sa.Text(), nullable=False),
    sa.Column("embedding", Vector(384), nullable=False),
    sa.Column("embedding_model", sa.Text(), nullable=False),
    sa.Column("source_version", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.CheckConstraint(
        "source_type IN ('INCIDENT', 'SOP', 'TROUBLESHOOTING', 'GUIDELINE')",
        name="ck_knowledge_source_type",
    ),
    sa.CheckConstraint("chunk_index >= 0", name="ck_knowledge_chunk_index"),
    sa.UniqueConstraint("source_type", "source_id", "chunk_index", name="uq_knowledge_source_chunk"),
)

sa.Index(
    "idx_knowledge_chunks_embedding_hnsw",
    knowledge_chunks.c.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
    postgresql_with={"m": 16, "ef_construction": 64},
)
