"""phase 32: product master - brands, item status, Bangla names, VAT / HS code, photos, variants

- ``brands`` replaces the free-text ``inventory_items.brand``. Spellings that differ only in
  case, spacing or Unicode form become one brand; the most-used spelling is its name.
- ``status`` (active / discontinued / archived) replaces the plain ``is_archived`` flag, which
  becomes a generated column so existing readers keep working.
- ``item_images``, ``item_variant_groups`` and the item columns that point to them.
- ``categories``: Bangla name, parent index, and no category may be its own parent.

Re-adding ``is_archived`` rewrites and locks ``inventory_items``: back up first and run outside
shop hours.

The downgrade restores the text brand and the plain flag, and maps ``goods`` to ``component``.
Lost: merged brand spellings, brands without items, the ``discontinued`` state, variant links,
image links (files stay on disk), Bangla names, HS codes and VAT rates.

Revision ID: e5c7a9d2b418
Revises: d4b8e2c6f173
Create Date: 2026-12-26
"""

import json
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5c7a9d2b418"
down_revision: str | None = "d4b8e2c6f173"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def brand_key(value: str) -> str:
    """Literal copy of ``app.domain.text.match_key`` (tests compare them)."""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def group_brands(rows: Iterable[tuple[str | None, datetime]]) -> dict[str, dict[str, Any]]:
    """Group (brand text, item created_at) rows into ``{key: {"name", "spellings"}}``.

    The name is the most-used spelling; ties go to the earliest item, then alphabetical order.
    Blank text is skipped.
    """
    counts: dict[str, Counter[str]] = {}
    first_seen: dict[str, datetime] = {}
    for raw, created_at in rows:
        spelling = " ".join(unicodedata.normalize("NFC", raw or "").split())
        key = brand_key(spelling)
        if not key:
            continue
        counts.setdefault(key, Counter())[spelling] += 1
        first_seen[spelling] = min(created_at, first_seen.get(spelling, created_at))
    return {
        key: {
            "name": min(spellings, key=lambda s: (-spellings[s], first_seen[s], s)),
            "spellings": sorted(spellings),
        }
        for key, spellings in counts.items()
    }


def _backfill_brands(conn: sa.Connection) -> None:
    items = conn.execute(
        sa.text("SELECT id, brand, created_at FROM inventory_items WHERE brand IS NOT NULL")
    ).all()
    groups = group_brands((row.brand, row.created_at) for row in items)
    if not groups:
        return
    ids = {key: uuid.uuid4() for key in groups}
    conn.execute(
        sa.text("INSERT INTO brands (id, name, name_key) VALUES (:id, :name, :key)"),
        [{"id": ids[key], "name": g["name"][:128], "key": key} for key, g in groups.items()],
    )
    linked = [
        {"item": row.id, "brand": ids[brand_key(row.brand)]}
        for row in items
        if brand_key(row.brand)
    ]
    conn.execute(sa.text("UPDATE inventory_items SET brand_id = :brand WHERE id = :item"), linked)
    done = conn.scalar(
        sa.text("SELECT count(*) FROM inventory_items WHERE brand_id IS NOT NULL")
    )
    if done != len(linked):
        raise RuntimeError(f"Brand backfill linked {done} of {len(linked)} items")
    merged = {g["name"]: g["spellings"] for g in groups.values() if len(g["spellings"]) > 1}
    conn.execute(
        sa.text(
            "INSERT INTO audit_logs (id, action, entity_type, entity_id, details) VALUES "
            "(:id, 'brand.backfill', 'brand', 'phase32', CAST(:details AS jsonb))"
        ),
        {
            "id": uuid.uuid4(),
            "details": json.dumps(
                {"brands": len(groups), "items": len(linked), "merged_spellings": merged},
                ensure_ascii=False,
            ),
        },
    )


def _timestamps() -> list[sa.Column[Any]]:
    return [
        sa.Column(
            name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        )
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    op.create_table(
        "brands",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_brands")),
        sa.UniqueConstraint("name_key", name=op.f("uq_brands_name_key")),
    )
    op.create_table(
        "item_variant_groups",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("name_bn", sa.String(160), nullable=True),
        sa.Column("attributes", postgresql.JSONB(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "jsonb_typeof(attributes) = 'array'",
            name=op.f("ck_item_variant_groups_attributes_is_array"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_item_variant_groups_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_item_variant_groups")),
    )
    op.create_table(
        "item_images",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("storage_path", sa.String(500), nullable=False),
        sa.Column("thumb_path", sa.String(500), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("uploaded_by", sa.UUID(), nullable=False),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_item_images_positive_size")),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_item_images_uploaded_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_item_images")),
        sa.UniqueConstraint("storage_path", name=op.f("uq_item_images_storage_path")),
        sa.UniqueConstraint("thumb_path", name=op.f("uq_item_images_thumb_path")),
    )

    # Categories
    op.execute("UPDATE categories SET parent_id = NULL WHERE parent_id = id")
    op.add_column("categories", sa.Column("name_bn", sa.String(96), nullable=True))
    op.create_index(op.f("ix_categories_parent_id"), "categories", ["parent_id"])
    op.create_check_constraint(
        op.f("ck_categories_not_own_parent"), "categories", "parent_id <> id"
    )

    # Items
    for column in (
        sa.Column("name_bn", sa.String(160), nullable=True),
        sa.Column("hs_code", sa.String(16), nullable=True),
        sa.Column("vat_rate", sa.Numeric(7, 4), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("brand_id", sa.UUID(), nullable=True),
        sa.Column("image_id", sa.UUID(), nullable=True),
        sa.Column("variant_group_id", sa.UUID(), nullable=True),
        sa.Column("variant_attributes", postgresql.JSONB(), nullable=True),
    ):
        op.add_column("inventory_items", column)

    # A plain column cannot be turned into a generated one (PostgreSQL 16): drop and re-add.
    op.execute("UPDATE inventory_items SET status = 'archived' WHERE is_archived")
    op.drop_index("ix_inventory_items_type_archived", table_name="inventory_items")
    op.drop_column("inventory_items", "is_archived")
    op.add_column(
        "inventory_items",
        sa.Column(
            "is_archived",
            sa.Boolean(),
            sa.Computed("status = 'archived'", persisted=True),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_inventory_items_type_archived", "inventory_items", ["item_type", "is_archived"]
    )

    _backfill_brands(op.get_bind())
    op.drop_column("inventory_items", "brand")

    op.create_check_constraint(
        op.f("ck_inventory_items_vat_rate_range"),
        "inventory_items",
        "vat_rate >= 0 AND vat_rate <= 100",
    )
    op.create_check_constraint(
        op.f("ck_inventory_items_status_values"),
        "inventory_items",
        "status IN ('active', 'discontinued', 'archived')",
    )
    op.create_check_constraint(
        op.f("ck_inventory_items_variant_group_and_attributes"),
        "inventory_items",
        "(variant_group_id IS NULL) = (variant_attributes IS NULL)",
    )
    for column_name, target in (
        ("brand_id", "brands"),
        ("image_id", "item_images"),
        ("variant_group_id", "item_variant_groups"),
    ):
        op.create_foreign_key(
            op.f(f"fk_inventory_items_{column_name}_{target}"),
            "inventory_items",
            target,
            [column_name],
            ["id"],
            ondelete="RESTRICT",
        )
    op.create_index(op.f("ix_inventory_items_brand_id"), "inventory_items", ["brand_id"])
    op.create_index(
        "uq_inventory_items_variant_combination",
        "inventory_items",
        ["variant_group_id", "variant_attributes"],
        unique=True,
        postgresql_where=sa.text("variant_group_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.add_column("inventory_items", sa.Column("brand", sa.String(128), nullable=True))
    op.execute(
        "UPDATE inventory_items i SET brand = b.name FROM brands b WHERE b.id = i.brand_id"
    )

    op.drop_index("ix_inventory_items_type_archived", table_name="inventory_items")
    op.drop_column("inventory_items", "is_archived")
    op.add_column(
        "inventory_items",
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.execute("UPDATE inventory_items SET is_archived = true WHERE status = 'archived'")
    op.alter_column("inventory_items", "is_archived", server_default=None)
    op.create_index(
        "ix_inventory_items_type_archived", "inventory_items", ["item_type", "is_archived"]
    )
    op.execute("UPDATE inventory_items SET item_type = 'component' WHERE item_type = 'goods'")

    op.drop_index("uq_inventory_items_variant_combination", table_name="inventory_items")
    op.drop_index(op.f("ix_inventory_items_brand_id"), table_name="inventory_items")
    op.drop_constraint(
        op.f("ck_inventory_items_variant_group_and_attributes"), "inventory_items", type_="check"
    )
    # Dropping a column also drops its own foreign key and single-column checks.
    for column_name in (
        "variant_attributes",
        "variant_group_id",
        "image_id",
        "brand_id",
        "status",
        "vat_rate",
        "hs_code",
        "name_bn",
    ):
        op.drop_column("inventory_items", column_name)

    op.drop_constraint(op.f("ck_categories_not_own_parent"), "categories", type_="check")
    op.drop_index(op.f("ix_categories_parent_id"), table_name="categories")
    op.drop_column("categories", "name_bn")

    op.drop_table("item_images")
    op.drop_table("item_variant_groups")
    op.drop_table("brands")
