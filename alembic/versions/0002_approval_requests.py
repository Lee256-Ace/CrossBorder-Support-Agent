"""approval_requests table for HITL

Revision ID: 0002_approval_requests
Revises: 0001_baseline_orders
Create Date: 2026-12-07
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0002_approval_requests"
down_revision: Union[str, None] = "0001_baseline_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS approval_requests (
            id SERIAL PRIMARY KEY,
            thread_id VARCHAR(64) NOT NULL,
            order_id VARCHAR(32),
            platform VARCHAR(16),
            intent VARCHAR(32),
            risk_score DOUBLE PRECISION NOT NULL DEFAULT 0,
            reason TEXT NOT NULL,
            draft_reply TEXT,
            status VARCHAR(16) NOT NULL DEFAULT 'pending',
            decision_comment TEXT,
            reviewer VARCHAR(64),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            decided_at TIMESTAMPTZ
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_approval_requests_thread_id "
        "ON approval_requests (thread_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_approval_requests_status "
        "ON approval_requests (status)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS approval_requests")
