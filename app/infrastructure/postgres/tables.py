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
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.CheckConstraint("status IN ('ACTIVE', 'EXPIRED', 'CANCELLED')", name="ck_policies_status"),
)

service_partners = sa.Table(
    "service_partners",
    metadata,
    sa.Column("partner_id", sa.Text(), primary_key=True),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("contact_phone", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'ACTIVE'")),
    sa.Column("capacity", sa.Integer(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.CheckConstraint("status IN ('ACTIVE', 'INACTIVE')", name="ck_service_partners_status"),
    sa.CheckConstraint("capacity >= 1", name="ck_service_partners_capacity"),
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
    sa.CheckConstraint(
        "service_type IN ('Battery', 'Tyre', 'Towing', 'Lockout')",
        name="ck_partner_services_type",
    ),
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
    sa.Column("location_note", sa.Text(), nullable=False, server_default=sa.text("''")),
    sa.Column("status", sa.Text(), nullable=False),
    sa.Column("assigned_partner_id", sa.Text(), sa.ForeignKey("service_partners.partner_id"), nullable=True),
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

request_status_history = sa.Table(
    "request_status_history",
    metadata,
    sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
    sa.Column("request_id", sa.Text(), sa.ForeignKey("assistance_requests.request_id", ondelete="CASCADE"), nullable=False),
    sa.Column("previous_status", sa.Text(), nullable=True),
    sa.Column("new_status", sa.Text(), nullable=False),
    sa.Column("changed_by", sa.Text(), nullable=False),
    sa.Column("note", sa.Text(), nullable=False, server_default=sa.text("''")),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(
        "previous_status IS NULL OR previous_status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')",
        name="ck_history_prev_status",
    ),
    sa.CheckConstraint(
        "new_status IN ('OPEN', 'ASSIGNED', 'EN_ROUTE', 'ARRIVED', 'COMPLETED', 'CANCELLED')",
        name="ck_history_new_status",
    ),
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
    sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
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
    sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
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
    sa.Column("source_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    sa.CheckConstraint(
        "source_type IN ('INCIDENT', 'SOP', 'TROUBLESHOOTING', 'GUIDELINE')",
        name="ck_knowledge_source_type",
    ),
    sa.CheckConstraint("chunk_index >= 0", name="ck_knowledge_chunk_index"),
    sa.UniqueConstraint("source_type", "source_id", "chunk_index", name="uq_knowledge_source_chunk"),
)


analytics_demo_daily = sa.Table(
    "analytics_demo_daily", metadata,
    sa.Column("day", sa.Date(), primary_key=True),
    sa.Column("pincode", sa.String(length=6), primary_key=True),
    sa.Column("issue_type", sa.Text(), primary_key=True),
    sa.Column("request_count", sa.Integer(), nullable=False),
    sa.Column("completed", sa.Integer(), nullable=False),
    sa.Column("cancelled", sa.Integer(), nullable=False),
    sa.Column("active", sa.Integer(), nullable=False),
    sa.Column("average_response_seconds", sa.Numeric(12, 2), nullable=False),
    sa.Column("average_completion_seconds", sa.Numeric(12, 2), nullable=False),
    sa.CheckConstraint("request_count >= 0 AND completed >= 0 AND cancelled >= 0 AND active >= 0"),
    sa.CheckConstraint("completed + cancelled + active = request_count"),
    sa.CheckConstraint("length(pincode) = 6 AND pincode >= '100000' AND pincode <= '999999'"),
    sa.CheckConstraint("issue_type IN ('Battery','Tyre','Towing','Lockout')"),
)
analytics_demo_partner_daily = sa.Table(
    "analytics_demo_partner_daily", metadata,
    sa.Column("day", sa.Date(), primary_key=True),
    sa.Column("partner_id", sa.Text(), primary_key=True),
    sa.Column("partner_name", sa.Text(), nullable=False),
    sa.Column("capacity", sa.Integer(), nullable=False),
    sa.Column("active_assignments", sa.Integer(), nullable=False),
    sa.Column("attributed_requests", sa.Integer(), nullable=False),
    sa.Column("completed_requests", sa.Integer(), nullable=False),
    sa.Column("utilisation_percent", sa.Numeric(5, 2), nullable=False),
    sa.CheckConstraint("capacity >= 1 AND active_assignments >= 0 AND attributed_requests >= 0 AND completed_requests >= 0"),
    sa.CheckConstraint("utilisation_percent >= 0 AND utilisation_percent <= 100"),
)

#  from proposing accidental drops or duplicate indexes.
sa.Index("idx_analytics_demo_daily_pincode_issue_day", analytics_demo_daily.c.pincode, analytics_demo_daily.c.issue_type, analytics_demo_daily.c.day)
sa.Index("idx_partner_pincodes_pincode", partner_pincodes.c.pincode, partner_pincodes.c.partner_id)
sa.Index("idx_partner_services_type", partner_services.c.service_type, partner_services.c.partner_id)
sa.Index("idx_requests_policy_created", assistance_requests.c.policy_id, assistance_requests.c.created_at.desc())
sa.Index("idx_requests_status_created", assistance_requests.c.status, assistance_requests.c.created_at.desc())
sa.Index("idx_requests_partner_status", assistance_requests.c.assigned_partner_id, assistance_requests.c.status)
sa.Index("idx_requests_pincode_issue_status", assistance_requests.c.pincode, assistance_requests.c.issue_type, assistance_requests.c.status)
sa.Index("idx_history_request_id", request_status_history.c.request_id, request_status_history.c.id)
sa.Index(
    "idx_outbox_unpublished_due",
    event_outbox.c.next_attempt_at.asc(),
    event_outbox.c.created_at.asc(),
    postgresql_where=sa.text("published_at IS NULL"),
)
sa.Index("idx_outbox_aggregate", event_outbox.c.aggregate_type, event_outbox.c.aggregate_id)
sa.Index(
    "idx_outbox_expired_lease",
    event_outbox.c.lease_expires_at,
    postgresql_where=sa.text("published_at IS NULL AND lease_expires_at IS NOT NULL"),
)
sa.Index("idx_knowledge_source", knowledge_chunks.c.source_type, knowledge_chunks.c.source_id)
sa.Index("idx_knowledge_metadata_gin", knowledge_chunks.c.metadata, postgresql_using="gin")
sa.Index(
    "idx_knowledge_chunks_embedding_hnsw",
    knowledge_chunks.c.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
    postgresql_with={"m": 16, "ef_construction": 64},
)
"),
    sa.CheckConstraint("issue_type IN ('Battery','Tyre','Towing','Lockout')"),
)
analytics_demo_partner_daily = sa.Table(
    "analytics_demo_partner_daily", metadata,
    sa.Column("day", sa.Date(), primary_key=True), sa.Column("partner_id", sa.Text(), primary_key=True),
    sa.Column("partner_name", sa.Text(), nullable=False), sa.Column("capacity", sa.Integer(), nullable=False),
    sa.Column("active_assignments", sa.Integer(), nullable=False), sa.Column("attributed_requests", sa.Integer(), nullable=False),
    sa.Column("completed_requests", sa.Integer(), nullable=False), sa.Column("utilisation_percent", sa.Numeric(5,2), nullable=False),
    sa.CheckConstraint("capacity >= 1 AND active_assignments >= 0 AND attributed_requests >= 0 AND completed_requests >= 0"),
    sa.CheckConstraint("utilisation_percent >= 0 AND utilisation_percent <= 100"),
)

# Match every explicit index in the Alembic revisions. Keeping these in target_metadata
# prevents autogenerate from proposing accidental drops or duplicate indexes.
sa.Index("idx_partner_pincodes_pincode", partner_pincodes.c.pincode, partner_pincodes.c.partner_id)
sa.Index("idx_partner_services_type", partner_services.c.service_type, partner_services.c.partner_id)
sa.Index("idx_requests_policy_created", assistance_requests.c.policy_id, assistance_requests.c.created_at.desc())
sa.Index("idx_requests_status_created", assistance_requests.c.status, assistance_requests.c.created_at.desc())
sa.Index("idx_requests_partner_status", assistance_requests.c.assigned_partner_id, assistance_requests.c.status)
sa.Index("idx_requests_pincode_issue_status", assistance_requests.c.pincode, assistance_requests.c.issue_type, assistance_requests.c.status)
sa.Index("idx_history_request_id", request_status_history.c.request_id, request_status_history.c.id)
sa.Index(
    "idx_outbox_unpublished_due",
    event_outbox.c.next_attempt_at.asc(),
    event_outbox.c.created_at.asc(),
    postgresql_where=sa.text("published_at IS NULL"),
)
sa.Index("idx_outbox_aggregate", event_outbox.c.aggregate_type, event_outbox.c.aggregate_id)
sa.Index(
    "idx_outbox_expired_lease",
    event_outbox.c.lease_expires_at,
    postgresql_where=sa.text("published_at IS NULL AND lease_expires_at IS NOT NULL"),
)
sa.Index("idx_knowledge_source", knowledge_chunks.c.source_type, knowledge_chunks.c.source_id)
sa.Index("idx_knowledge_metadata_gin", knowledge_chunks.c.metadata, postgresql_using="gin")
sa.Index(
    "idx_knowledge_chunks_embedding_hnsw",
    knowledge_chunks.c.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
    postgresql_with={"m": 16, "ef_construction": 64},
)
