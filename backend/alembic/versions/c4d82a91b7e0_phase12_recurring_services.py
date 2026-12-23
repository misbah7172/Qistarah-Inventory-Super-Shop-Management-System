"""phase12_recurring_services

Revision ID: c4d82a91b7e0
Revises: a7e91f20c3b4
Create Date: 2026-12-20 14:55:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4d82a91b7e0"
down_revision: str | Sequence[str] | None = "a7e91f20c3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "inventory_items",
        sa.Column(
            "is_recurring",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )
    op.add_column(
        "inventory_items",
        sa.Column("billing_period_months", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        "positive_billing_period_months",
        "inventory_items",
        "billing_period_months IS NULL OR billing_period_months > 0",
    )

    op.create_table(
        "service_subscriptions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("subscription_code", sa.String(length=48), nullable=False),
        sa.Column("service_item_id", sa.UUID(), nullable=False),
        sa.Column("recipient_id", sa.UUID(), nullable=True),
        sa.Column("party_name", sa.String(length=160), nullable=False),
        sa.Column("direction", sa.String(length=24), nullable=False),
        sa.Column("reference_label", sa.String(length=160), nullable=True),
        sa.Column(
            "billing_period_months",
            sa.Integer(),
            nullable=False,
            server_default="12",
        ),
        sa.Column(
            "periods_per_cycle",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("last_renewed_date", sa.Date(), nullable=True),
        sa.Column("next_renewal_date", sa.Date(), nullable=False),
        sa.Column(
            "recurring_cost",
            sa.Numeric(precision=14, scale=4),
            nullable=False,
            server_default="0",
        ),
        sa.Column("recurring_price", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column(
            "auto_renew",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default="active",
        ),
        sa.Column(
            "renewal_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("source_shipment_id", sa.UUID(), nullable=True),
        sa.Column("source_po_id", sa.UUID(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "billing_period_months > 0",
            name=op.f("ck_service_subscriptions_positive_sub_period_months"),
        ),
        sa.CheckConstraint(
            "periods_per_cycle > 0",
            name=op.f("ck_service_subscriptions_positive_sub_periods_per_cycle"),
        ),
        sa.CheckConstraint(
            "recurring_cost >= 0",
            name=op.f("ck_service_subscriptions_non_negative_sub_cost"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_service_subscriptions_created_by_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["recipient_id"],
            ["recipients.id"],
            name=op.f("fk_service_subscriptions_recipient_id_recipients"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["service_item_id"],
            ["inventory_items.id"],
            name=op.f("fk_service_subscriptions_service_item_id_inventory_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_po_id"],
            ["purchase_orders.id"],
            name=op.f("fk_service_subscriptions_source_po_id_purchase_orders"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_shipment_id"],
            ["shipments.id"],
            name=op.f("fk_service_subscriptions_source_shipment_id_shipments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_subscriptions")),
    )
    op.create_index(
        "ix_service_subscriptions_renewal",
        "service_subscriptions",
        ["next_renewal_date"],
        unique=False,
    )
    op.create_index(
        "ix_service_subscriptions_service",
        "service_subscriptions",
        ["service_item_id"],
        unique=False,
    )
    op.create_index(
        "ix_service_subscriptions_status",
        "service_subscriptions",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_service_subscriptions_subscription_code"),
        "service_subscriptions",
        ["subscription_code"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_service_subscriptions_subscription_code"),
        table_name="service_subscriptions",
    )
    op.drop_index("ix_service_subscriptions_status", table_name="service_subscriptions")
    op.drop_index("ix_service_subscriptions_service", table_name="service_subscriptions")
    op.drop_index("ix_service_subscriptions_renewal", table_name="service_subscriptions")
    op.drop_table("service_subscriptions")
    op.drop_constraint("positive_billing_period_months", "inventory_items", type_="check")
    op.drop_column("inventory_items", "billing_period_months")
    op.drop_column("inventory_items", "is_recurring")
