"""phase 36: reorder levels per branch, selling below zero, samples account

- ``item_branch_settings``: reorder level, reorder quantity and maximum level of an item in one
  branch. NULL = the company default (``inventory_items.min_stock_threshold``).
- ``system_settings.allow_negative_stock`` (off) and ``inventory_items.negative_stock_policy``
  (``inherit``): only posting a sale may take stock below zero, and only when these allow it.
- ``inventory_balances``: on hand may be negative while nothing is reserved and the row has a
  cost (the cost the sold goods were booked at).
- ``stock_cost_settlements``: one row for every cost difference posted when goods arrive while
  stock is below zero.
- ``default_negative_stock_account_id`` (5050) and ``default_samples_account_id`` (6300); the
  accounts themselves are made at startup (``bootstrap_accounting_defaults``).

Nothing is backfilled: the defaults keep the behaviour of the older version.

The downgrade always refuses while stock is below zero. It also refuses while there are branch
settings, cost settlements, items or a company setting that allow negative stock, or adjustments
with a reason the older version does not know. ``alembic -x drop_stock_rules=yes downgrade ...``
removes the settings and settlement rows and renames the reasons (expiry to damaged, loss to
shrinkage, sample to internal_use). Journals and accounts stay.

Revision ID: d8b5f2c4e917
Revises: c3e8a1f5d702
Create Date: 2026-12-26
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "d8b5f2c4e917"
down_revision: str | Sequence[str] | None = "c3e8a1f5d702"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")

ACCOUNT_SETTINGS = ("default_negative_stock_account_id", "default_samples_account_id")
OLD_REASONS = {"expiry": "damaged", "loss": "shrinkage", "sample": "internal_use"}
UUID = postgresql.UUID(as_uuid=True)
QTY = sa.Numeric(14, 4)


def upgrade() -> None:
    op.create_table(
        "item_branch_settings",
        sa.Column("id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("reorder_level", QTY, nullable=True),
        sa.Column("reorder_qty", QTY, nullable=True),
        sa.Column("max_level", QTY, nullable=True),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("updated_by", UUID, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "reorder_level >= 0", name=op.f("ck_item_branch_settings_non_negative_level")
        ),
        sa.CheckConstraint("reorder_qty > 0", name=op.f("ck_item_branch_settings_positive_qty")),
        sa.CheckConstraint("max_level > 0", name=op.f("ck_item_branch_settings_positive_max")),
        sa.CheckConstraint(
            "max_level > reorder_level", name=op.f("ck_item_branch_settings_max_above_level")
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["inventory_items.id"],
            name=op.f("fk_item_branch_settings_item_id_inventory_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["branch_id"],
            ["branches.id"],
            name=op.f("fk_item_branch_settings_branch_id_branches"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_item_branch_settings_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_item_branch_settings_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_item_branch_settings")),
        sa.UniqueConstraint("item_id", "branch_id", name="uq_item_branch_settings_item_branch"),
    )
    op.create_index("ix_item_branch_settings_branch_id", "item_branch_settings", ["branch_id"])

    op.create_table(
        "stock_cost_settlements",
        sa.Column("id", UUID, nullable=False),
        sa.Column("stock_movement_id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        sa.Column("location_id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("quantity_settled", QTY, nullable=False),
        sa.Column("held_unit_cost", QTY, nullable=False),
        sa.Column("incoming_unit_cost", QTY, nullable=False),
        sa.Column("amount", QTY, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "quantity_settled > 0", name=op.f("ck_stock_cost_settlements_positive_quantity")
        ),
        sa.CheckConstraint("amount <> 0", name=op.f("ck_stock_cost_settlements_non_zero_amount")),
        sa.ForeignKeyConstraint(
            ["stock_movement_id"],
            ["stock_movements.id"],
            name=op.f("fk_stock_cost_settlements_stock_movement_id_stock_movements"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["inventory_items.id"],
            name=op.f("fk_stock_cost_settlements_item_id_inventory_items"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["location_id"],
            ["locations.id"],
            name=op.f("fk_stock_cost_settlements_location_id_locations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["branch_id"],
            ["branches.id"],
            name=op.f("fk_stock_cost_settlements_branch_id_branches"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_cost_settlements")),
        sa.UniqueConstraint(
            "stock_movement_id", name=op.f("uq_stock_cost_settlements_stock_movement_id")
        ),
    )
    op.create_index(
        "ix_stock_cost_settlements_branch_date",
        "stock_cost_settlements",
        ["branch_id", "created_at"],
    )
    op.create_index("ix_stock_cost_settlements_item_id", "stock_cost_settlements", ["item_id"])

    op.add_column(
        "system_settings",
        sa.Column(
            "allow_negative_stock", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    for column in ACCOUNT_SETTINGS:
        op.add_column("system_settings", sa.Column(column, UUID, nullable=True))
        op.create_foreign_key(
            op.f(f"fk_system_settings_{column}_accounts"),
            "system_settings",
            "accounts",
            [column],
            ["id"],
            ondelete="SET NULL",
        )

    op.add_column(
        "inventory_items",
        sa.Column(
            "negative_stock_policy", sa.String(16), server_default="inherit", nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_inventory_items_negative_stock_policy_values"),
        "inventory_items",
        "negative_stock_policy IN ('inherit', 'allow', 'block')",
    )

    op.drop_constraint(
        op.f("ck_inventory_balances_non_negative_on_hand"), "inventory_balances", type_="check"
    )
    op.drop_constraint(
        op.f("ck_inventory_balances_on_hand_ge_reserved"), "inventory_balances", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_inventory_balances_on_hand_ge_reserved"),
        "inventory_balances",
        "quantity_on_hand >= quantity_reserved "
        "OR (quantity_on_hand < 0 AND quantity_reserved = 0)",
    )
    op.create_check_constraint(
        op.f("ck_inventory_balances_negative_has_cost"),
        "inventory_balances",
        "quantity_on_hand >= 0 OR unit_cost > 0",
    )


def _count(sql: str) -> int:
    return int(op.get_bind().scalar(sa.text(sql)) or 0)


def downgrade() -> None:
    op.execute(
        "LOCK TABLE inventory_items, inventory_balances, stock_adjustments, system_settings, "
        "item_branch_settings, stock_cost_settlements IN ACCESS EXCLUSIVE MODE"
    )
    negative = _count("SELECT count(*) FROM inventory_balances WHERE quantity_on_hand < 0")
    if negative:
        raise RuntimeError(
            f"{negative} stock balances are below zero and the older version cannot hold them. "
            "Receive the goods or correct the stock with an adjustment first"
        )
    if context.get_x_argument(as_dictionary=True).get("drop_stock_rules") != "yes":
        reasons = ", ".join(f"'{reason}'" for reason in OLD_REASONS)
        found = {
            "branch reorder settings": _count("SELECT count(*) FROM item_branch_settings"),
            "cost settlements": _count("SELECT count(*) FROM stock_cost_settlements"),
            "items with their own negative stock policy": _count(
                "SELECT count(*) FROM inventory_items WHERE negative_stock_policy <> 'inherit'"
            ),
            "company setting that allows negative stock": _count(
                "SELECT count(*) FROM system_settings WHERE allow_negative_stock"
            ),
            "adjustments for expiry, loss or samples": _count(
                f"SELECT count(*) FROM stock_adjustments WHERE reason_category IN ({reasons})"
            ),
        }
        text = ", ".join(f"{count} {label}" for label, count in found.items() if count)
        if text:
            raise RuntimeError(
                f"The older version cannot hold: {text}. Restore a backup, or run "
                "'alembic -x drop_stock_rules=yes downgrade ...' to drop them"
            )
    for new, old in OLD_REASONS.items():
        changed = op.get_bind().execute(
            sa.text(
                "UPDATE stock_adjustments SET reason_category = :old WHERE reason_category = :new"
            ),
            {"old": old, "new": new},
        )
        if changed.rowcount:
            log.warning("%s adjustments: reason '%s' is now '%s'", changed.rowcount, new, old)

    op.drop_constraint(
        op.f("ck_inventory_balances_negative_has_cost"), "inventory_balances", type_="check"
    )
    op.drop_constraint(
        op.f("ck_inventory_balances_on_hand_ge_reserved"), "inventory_balances", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_inventory_balances_on_hand_ge_reserved"),
        "inventory_balances",
        "quantity_on_hand >= quantity_reserved",
    )
    op.create_check_constraint(
        op.f("ck_inventory_balances_non_negative_on_hand"),
        "inventory_balances",
        "quantity_on_hand >= 0",
    )

    op.drop_constraint(
        op.f("ck_inventory_items_negative_stock_policy_values"), "inventory_items", type_="check"
    )
    op.drop_column("inventory_items", "negative_stock_policy")
    for column in ACCOUNT_SETTINGS:
        op.drop_constraint(
            op.f(f"fk_system_settings_{column}_accounts"), "system_settings", type_="foreignkey"
        )
        op.drop_column("system_settings", column)
    op.drop_column("system_settings", "allow_negative_stock")
    op.drop_table("stock_cost_settlements")
    op.drop_table("item_branch_settings")
