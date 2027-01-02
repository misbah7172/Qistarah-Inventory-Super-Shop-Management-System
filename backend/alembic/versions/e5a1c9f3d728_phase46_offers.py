"""phase 46: offers that the counter applies by itself

- ``promotions``: percentage, special price, buy X get Y free, more pieces = more discount.
- ``sales_invoice_lines``: the offer of a line, its saving (a part of ``discount_amount``) and a
  copy of its rule, so a later return calculates with the offer as it was.
- ``sales_invoices.offer_discount_total``.
- grants ``promotions:read`` and ``promotions:manage`` with ``role.system_grant`` audit rows.

The downgrade refuses while bills with an offer exist: without the copy, returns of these goods
would give back too much. It revokes only the grants this migration added.

Revision ID: e5a1c9f3d728
Revises: b8f2c6d4a917
Create Date: 2027-01-02
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5a1c9f3d728"
down_revision: str | Sequence[str] | None = "b8f2c6d4a917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
MOMENT = sa.DateTime(timezone=True)
MONEY = sa.Numeric(14, 4)
_MIGRATION = "phase46_offers"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("cashier", "promotions:read"),
    ("branch_manager", "promotions:read"),
    ("owner_admin", "promotions:read"),
    ("super_admin", "promotions:read"),
    ("owner_admin", "promotions:manage"),
    ("super_admin", "promotions:manage"),
]
# Permissions this step adds to app.domain.permissions.COST_BEARING_PERMISSIONS.
COST_BEARING: frozenset[str] = frozenset({"promotions:manage"})


def _audit(action: str, role_id: object, details: dict[str, object]) -> None:
    op.get_bind().execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {
            "action": action,
            "eid": str(role_id),
            "details": json.dumps({**details, "migration": _MIGRATION}),
        },
    )


def upgrade() -> None:
    op.create_table(
        "promotions",
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("name_bn", sa.String(120), nullable=True),
        sa.Column("rule", postgresql.JSONB(), nullable=False),
        sa.Column("applies_to", sa.String(16), nullable=False),
        sa.Column("item_ids", postgresql.ARRAY(UUID), server_default="{}", nullable=False),
        sa.Column("category_ids", postgresql.ARRAY(UUID), server_default="{}", nullable=False),
        sa.Column("branch_ids", postgresql.ARRAY(UUID), nullable=True),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column(
            "allow_extra_discount", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "for_price_groups", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("below_minimum_confirmed_by", UUID, nullable=True),
        sa.Column("below_minimum_confirmed_at", MOMENT, nullable=True),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("created_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "applies_to IN ('all', 'products', 'categories')",
            name=op.f("ck_promotions_applies_to_values"),
        ),
        sa.CheckConstraint(
            "(applies_to = 'products') = (cardinality(item_ids) > 0) AND "
            "(applies_to = 'categories') = (cardinality(category_ids) > 0)",
            name=op.f("ck_promotions_has_its_goods"),
        ),
        sa.CheckConstraint(
            "ends_on IS NULL OR ends_on >= starts_on", name=op.f("ck_promotions_dates_in_order")
        ),
        sa.CheckConstraint(
            "branch_ids IS NULL OR cardinality(branch_ids) > 0",
            name=op.f("ck_promotions_has_branches"),
        ),
        sa.CheckConstraint(
            "(below_minimum_confirmed_by IS NULL) = (below_minimum_confirmed_at IS NULL)",
            name=op.f("ck_promotions_confirmed_by_somebody"),
        ),
        *(
            sa.ForeignKeyConstraint(
                [column], ["users.id"],
                name=op.f(f"fk_promotions_{column}_users"), ondelete="RESTRICT",
            )
            for column in ("below_minimum_confirmed_by", "created_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_promotions")),
    )
    op.create_index(
        "ix_promotions_running", "promotions", ["starts_on"],
        postgresql_where=sa.text("is_active"),
    )

    op.add_column(
        "sales_invoices",
        sa.Column("offer_discount_total", MONEY, server_default="0", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_sales_invoices_offer_discount_within_total"),
        "sales_invoices",
        "offer_discount_total >= 0 AND offer_discount_total + bill_discount_total "
        "<= discount_total",
    )
    op.add_column("sales_invoice_lines", sa.Column("promotion_id", UUID, nullable=True))
    op.add_column("sales_invoice_lines", sa.Column("offer", postgresql.JSONB(), nullable=True))
    op.add_column(
        "sales_invoice_lines",
        sa.Column("offer_discount_amount", MONEY, server_default="0", nullable=False),
    )
    op.create_foreign_key(
        op.f("fk_sales_invoice_lines_promotion_id_promotions"),
        "sales_invoice_lines", "promotions", ["promotion_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index(
        "ix_sales_invoice_lines_promotion_id", "sales_invoice_lines", ["promotion_id"],
        postgresql_where=sa.text("promotion_id IS NOT NULL"),
    )
    op.create_check_constraint(
        op.f("ck_sales_invoice_lines_offer_discount_within_line"),
        "sales_invoice_lines",
        "offer_discount_amount >= 0 AND offer_discount_amount + bill_discount_amount "
        "<= discount_amount",
    )
    op.create_check_constraint(
        op.f("ck_sales_invoice_lines_offer_complete"),
        "sales_invoice_lines",
        "(promotion_id IS NULL) = (offer IS NULL) AND "
        "(promotion_id IS NOT NULL OR offer_discount_amount = 0)",
    )

    for code, permission in _GRANTS:
        role_id = op.get_bind().scalar(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) "
                "SELECT id, :perm FROM roles WHERE code = :code AND is_system "
                "ON CONFLICT DO NOTHING RETURNING role_id"
            ),
            {"code": code, "perm": permission},
        )
        if role_id is not None:
            _audit(
                "role.system_grant",
                role_id,
                {"code": code, "permissions_added": [permission], "permission": permission},
            )


def downgrade() -> None:
    conn = op.get_bind()
    op.execute("LOCK TABLE sales_invoice_lines, promotions IN ACCESS EXCLUSIVE MODE")
    used = conn.scalar(
        sa.text("SELECT count(*) FROM sales_invoice_lines WHERE promotion_id IS NOT NULL")
    )
    if used:
        raise RuntimeError(
            f"{used} lines of bills have an offer. Returns of these goods need it; restore a "
            "backup from before phase 46 instead"
        )
    # Only what this migration granted and nobody revoked since.
    for role_id, role_code, permission in conn.execute(
        sa.text(
            "SELECT r.id, r.code, a.details->>'permission' "
            "FROM audit_logs a JOIN roles r ON CAST(r.id AS TEXT) = a.entity_id "
            "WHERE a.entity_type = 'role' AND a.details->>'migration' = :migration "
            "AND a.details ? 'permission' "
            "GROUP BY 1, 2, 3 HAVING count(*) FILTER (WHERE a.action = 'role.system_grant') "
            "> count(*) FILTER (WHERE a.action = 'role.system_revoke') ORDER BY 2, 3"
        ),
        {"migration": _MIGRATION},
    ).all():
        removed = conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :rid AND permission = :perm"),
            {"rid": role_id, "perm": permission},
        )
        if removed.rowcount:
            _audit(
                "role.system_revoke",
                role_id,
                {
                    "code": role_code,
                    "permissions_removed": [permission],
                    "permission": permission,
                },
            )
    for name in ("offer_complete", "offer_discount_within_line"):
        op.drop_constraint(
            op.f(f"ck_sales_invoice_lines_{name}"), "sales_invoice_lines", type_="check"
        )
    op.drop_index("ix_sales_invoice_lines_promotion_id", table_name="sales_invoice_lines")
    op.drop_constraint(
        op.f("fk_sales_invoice_lines_promotion_id_promotions"), "sales_invoice_lines",
        type_="foreignkey",
    )
    for column in ("offer_discount_amount", "offer", "promotion_id"):
        op.drop_column("sales_invoice_lines", column)
    op.drop_constraint(
        op.f("ck_sales_invoices_offer_discount_within_total"), "sales_invoices", type_="check"
    )
    op.drop_column("sales_invoices", "offer_discount_total")
    op.drop_index("ix_promotions_running", table_name="promotions")
    op.drop_table("promotions")
