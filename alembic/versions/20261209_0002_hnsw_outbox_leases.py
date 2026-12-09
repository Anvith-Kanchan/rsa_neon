"""Add HNSW cosine index and transactional outbox publisher leases.

Revision ID: 20261209_0002
Revises: 20261209_0001
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261209_0002"
down_revision = "20261209_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("event_outbox", sa.Column("lease_owner", sa.Text(), nullable=True))
    op.add_column(
        "event_outbox",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        CREATE INDEX idx_knowledge_chunks_embedding_hnsw
        ON knowledge_chunks
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
        """
    )
    op.execute(
        """
        CREATE INDEX idx_outbox_expired_lease
        ON event_outbox (lease_expires_at)
        WHERE published_at IS NULL AND lease_expires_at IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_outbox_expired_lease")
    op.execute("DROP INDEX IF EXISTS idx_knowledge_chunks_embedding_hnsw")
    op.drop_column("event_outbox", "lease_expires_at")
    op.drop_column("event_outbox", "lease_owner")
