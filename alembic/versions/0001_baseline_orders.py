"""baseline orders schema

采用幂等 DDL（IF NOT EXISTS），既能让全新数据库从零建表，
也能让已经通过 ``create_all`` + 手工 ALTER 建好的开发库直接纳入 Alembic 管理。

Revision ID: 0001_baseline_orders
Revises:
Create Date: 2026-12-07
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0001_baseline_orders"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id SERIAL PRIMARY KEY,
            order_id VARCHAR(32) NOT NULL,
            platform VARCHAR(16) NOT NULL,
            customer_email_suffix VARCHAR(8) NOT NULL,
            status VARCHAR(16) NOT NULL,
            paid_amount NUMERIC(10, 2) NOT NULL,
            currency VARCHAR(8) NOT NULL,
            items_summary VARCHAR(255) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    # P2 扩展列：已有库补列时同样保持幂等
    op.execute(
        """
        ALTER TABLE orders
            ADD COLUMN IF NOT EXISTS sku VARCHAR(64),
            ADD COLUMN IF NOT EXISTS tracking_no VARCHAR(64),
            ADD COLUMN IF NOT EXISTS fulfillment_type VARCHAR(16),
            ADD COLUMN IF NOT EXISTS tax_mode VARCHAR(8)
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_orders_order_id ON orders (order_id)"
    )


def downgrade() -> None:
    # 基线迁移不回滚，避免误删业务数据
    pass
