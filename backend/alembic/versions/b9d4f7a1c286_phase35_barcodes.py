"""phase 35: barcode lookup key, kinds, pack barcodes, primary codes, scale labels

- ``barcodes.scan_key``: one normalised lookup value, unique among active rows (UPC-A and EAN-13
  forms of a number, and lower and upper case, are the same code).
- ``barcode_kind``, ``item_unit_id`` (the pack a code stands for) and ``is_primary``.
- ``inventory_items.scale_code`` and ``system_settings.scale_barcode_formats``.
- Indexes on ``lower(sku)`` and ``lower(serial_number)``, used by every scan.

Active codes that become equal: on the same item (or serial, or shipment) the oldest stays active
and the others are switched off; both forms still scan. On different ones the upgrade stops and
lists them: delete one of the two, then run it again.

The downgrade refuses while there are pack barcodes, scale codes or scale formats: the older
version would sell a carton code as one piece. ``alembic -x drop_barcodes=yes downgrade ...``
deletes them. Codes the upgrade switched off stay off.

Revision ID: b9d4f7a1c286
Revises: a8c2e6f4b917
Create Date: 2026-12-26
"""

import json
import logging
import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "b9d4f7a1c286"
down_revision: str | Sequence[str] | None = "a8c2e6f4b917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BATCH = 1000
log = logging.getLogger("alembic.runtime.migration")

# ---- Frozen copy of app.domain.barcodes (migrations do not import app code).
_AIM_ID = re.compile(r"\][A-Za-z][0-9A-Za-z]")
_INVISIBLE = frozenset("\u200b\u200c\u200d\u200e\u200f\u2060\ufeff")


def _clean_scan(raw: str) -> str:
    text = "".join(
        ch for ch in raw if ch not in _INVISIBLE and unicodedata.category(ch) != "Cc"
    ).strip()
    if _AIM_ID.match(text):
        text = text[3:].strip()
    return "".join(
        str(unicodedata.decimal(ch)) if unicodedata.category(ch) == "Nd" else ch for ch in text
    )


def _is_gtin(value: str) -> bool:
    if len(value) not in (8, 12, 13, 14) or not (value.isascii() and value.isdigit()):
        return False
    body = reversed(value[:-1])
    total = sum(int(ch) * (3 if i % 2 == 0 else 1) for i, ch in enumerate(body))
    return str(-total % 10) == value[-1]


def _scan_key(value: str) -> str:
    code = _clean_scan(value) or value
    if _is_gtin(code):
        if len(code) == 12:
            return "0" + code
        if len(code) == 14 and code[0] == "0":
            return code[1:]
    return code.lower()


def _kind(value: str) -> str:
    if value.lower().startswith("qst-itm-"):
        return "internal"
    key = _scan_key(value)
    if not _is_gtin(key):
        return "legacy"
    if len(key) == 8:
        in_shop = key[0] in "02"
    else:
        number = key[1:] if len(key) == 14 else key
        in_shop = number[:2] in ("02", "04") or number[0] == "2"
    return "legacy" if in_shop else "manufacturer"


# ----


def _count(sql: str) -> int:
    return int(op.get_bind().scalar(sa.text(sql)) or 0)


def _fill_keys() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, barcode_value, item_id FROM barcodes ORDER BY id")
    ).all()
    update = sa.text("UPDATE barcodes SET scan_key = :key, barcode_kind = :kind WHERE id = :id")
    for start in range(0, len(rows), BATCH):
        conn.execute(
            update,
            [
                {
                    "id": row.id,
                    "key": _scan_key(row.barcode_value),
                    "kind": None if row.item_id is None else _kind(row.barcode_value),
                }
                for row in rows[start : start + BATCH]
            ],
        )


def _settle_equal_codes() -> None:
    """Leave one active row per key; stop when a key has two owners."""
    conn = op.get_bind()
    groups: dict[str, list[Any]] = defaultdict(list)
    for row in conn.execute(
        sa.text(
            "SELECT b.id, b.scan_key, b.barcode_value, "
            "  coalesce(b.item_id, b.serial_unit_id, b.shipment_id) AS owner, "
            "  CASE WHEN b.item_id IS NOT NULL THEN 'SKU ' || i.sku "
            "       WHEN b.serial_unit_id IS NOT NULL THEN 'serial ' || s.serial_number "
            "       ELSE 'shipment ' || coalesce(h.shipment_code, '?') END AS name "
            "FROM barcodes b "
            "LEFT JOIN inventory_items i ON i.id = b.item_id "
            "LEFT JOIN serial_units s ON s.id = b.serial_unit_id "
            "LEFT JOIN shipments h ON h.id = b.shipment_id "
            "WHERE b.is_active AND b.scan_key IN ("
            "  SELECT scan_key FROM barcodes WHERE is_active GROUP BY scan_key "
            "  HAVING count(*) > 1) "
            "ORDER BY b.scan_key, b.created_at, b.id"
        )
    ):
        groups[row.scan_key].append(row)

    conflicts = [
        " / ".join(f"{row.barcode_value} ({row.name})" for row in rows)
        for rows in groups.values()
        if len({row.owner for row in rows}) > 1
    ]
    if conflicts:
        raise RuntimeError(
            "These barcodes are the same code on different products. Delete one of each in the "
            f"old version, then upgrade again: {'; '.join(conflicts)}"
        )
    switched_off = [row for rows in groups.values() for row in rows[1:]]
    if not switched_off:
        return
    conn.execute(
        sa.text("UPDATE barcodes SET is_active = false WHERE id = :id"),
        [{"id": row.id} for row in switched_off],
    )
    names = [f"{row.barcode_value} ({row.name})" for row in switched_off]
    log.warning(
        "%s barcodes are another form of an older code of the same product and were switched "
        "off (they still scan): %s", len(names), ", ".join(names),
    )
    conn.execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, 'barcode.system_deactivate', 'barcode', "
            "'phase35', CAST(:details AS JSONB))"
        ),
        {"details": json.dumps({"migration": "phase35_barcodes", "barcodes": names})},
    )


def upgrade() -> None:
    # Nobody may add a code between the backfill and the unique index.
    op.execute("LOCK TABLE barcodes IN SHARE ROW EXCLUSIVE MODE")
    before = _count("SELECT count(*) FROM barcodes")

    op.add_column("barcodes", sa.Column("scan_key", sa.String(256), nullable=True))
    op.add_column("barcodes", sa.Column("barcode_kind", sa.String(16), nullable=True))
    op.add_column("barcodes", sa.Column("item_unit_id", sa.UUID(), nullable=True))
    op.add_column(
        "barcodes",
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default="false"),
    )
    _fill_keys()
    _settle_equal_codes()
    op.execute(
        "UPDATE barcodes SET is_primary = true WHERE id IN ("
        "  SELECT DISTINCT ON (item_id) id FROM barcodes "
        "  WHERE is_active AND item_id IS NOT NULL "
        "  ORDER BY item_id, barcode_kind = 'manufacturer' DESC, created_at DESC, id)"
    )

    op.alter_column("barcodes", "scan_key", nullable=False)
    op.create_foreign_key(
        "fk_barcodes_unit_of_item",
        "barcodes", "item_units", ["item_unit_id", "item_id"], ["id", "item_id"],
    )
    for name, condition in (
        ("kind_values", "barcode_kind IN ('manufacturer', 'internal', 'legacy')"),
        ("kind_of_item", "(barcode_kind IS NULL) = (item_id IS NULL)"),
        ("unit_of_item", "item_unit_id IS NULL OR item_id IS NOT NULL"),
        ("primary_of_item", "NOT is_primary OR (item_id IS NOT NULL AND is_active)"),
    ):
        op.create_check_constraint(op.f(f"ck_barcodes_{name}"), "barcodes", condition)
    op.create_index(
        "uq_barcodes_scan_key_active", "barcodes", ["scan_key"],
        unique=True, postgresql_where=sa.text("is_active"),
    )
    op.create_index(
        "uq_barcodes_primary", "barcodes", ["item_id", "item_unit_id"],
        unique=True, postgresql_where=sa.text("is_primary"), postgresql_nulls_not_distinct=True,
    )
    op.create_index("ix_barcodes_item_unit_id", "barcodes", ["item_unit_id"])

    op.add_column("inventory_items", sa.Column("scale_code", sa.Integer(), nullable=True))
    op.create_unique_constraint(
        op.f("uq_inventory_items_scale_code"), "inventory_items", ["scale_code"]
    )
    op.create_check_constraint(
        op.f("ck_inventory_items_scale_code_range"),
        "inventory_items",
        "scale_code BETWEEN 1 AND 999999",
    )
    # Not unique: old data must not block the upgrade.
    op.create_index("ix_inventory_items_sku_lower", "inventory_items", [sa.text("lower(sku)")])
    op.create_index(
        "ix_serial_units_serial_number_lower", "serial_units", [sa.text("lower(serial_number)")]
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "scale_barcode_formats", postgresql.JSONB(), nullable=False, server_default="[]"
        ),
    )

    after = _count("SELECT count(*) FROM barcodes")
    if after != before:
        raise RuntimeError(f"Barcode count changed from {before} to {after}")
    # At most one per item is in its index; at least one is what the older rows must get.
    without = _count(
        "SELECT count(DISTINCT item_id) FROM barcodes b WHERE is_active AND item_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM barcodes p WHERE p.item_id = b.item_id AND p.is_primary)"
    )
    if without:
        raise RuntimeError(f"{without} items with barcodes have no primary barcode")


def downgrade() -> None:
    op.execute("LOCK TABLE inventory_items, barcodes, system_settings IN ACCESS EXCLUSIVE MODE")
    if context.get_x_argument(as_dictionary=True).get("drop_barcodes") != "yes":
        found = {
            "pack barcodes": _count(
                "SELECT count(*) FROM barcodes WHERE item_unit_id IS NOT NULL"
            ),
            "items with a scale code": _count(
                "SELECT count(*) FROM inventory_items WHERE scale_code IS NOT NULL"
            ),
            "scale formats": _count(
                "SELECT coalesce(sum(jsonb_array_length(scale_barcode_formats)), 0) "
                "FROM system_settings"
            ),
        }
        text = ", ".join(f"{count} {label}" for label, count in found.items() if count)
        if text:
            raise RuntimeError(
                f"The older version cannot hold: {text}. Restore a backup, or run "
                "'alembic -x drop_barcodes=yes downgrade ...' to delete them"
            )
    lost = op.get_bind().execute(
        sa.text(
            "SELECT b.barcode_value, i.sku, u.unit_code FROM barcodes b "
            "JOIN inventory_items i ON i.id = b.item_id "
            "JOIN item_units u ON u.id = b.item_unit_id ORDER BY i.sku, u.unit_code, 1"
        )
    ).all()
    for value, sku, unit in lost:
        log.warning("Pack barcode deleted: %s (SKU %s, %s)", value, sku, unit)
    op.execute("DELETE FROM barcodes WHERE item_unit_id IS NOT NULL")

    op.drop_column("system_settings", "scale_barcode_formats")
    op.drop_index("ix_serial_units_serial_number_lower", "serial_units")
    op.drop_index("ix_inventory_items_sku_lower", "inventory_items")
    op.drop_constraint(op.f("ck_inventory_items_scale_code_range"), "inventory_items")
    op.drop_constraint(op.f("uq_inventory_items_scale_code"), "inventory_items")
    op.drop_column("inventory_items", "scale_code")

    op.drop_index("ix_barcodes_item_unit_id", "barcodes")
    op.drop_index("uq_barcodes_primary", "barcodes")
    op.drop_index("uq_barcodes_scan_key_active", "barcodes")
    for name in ("primary_of_item", "unit_of_item", "kind_of_item", "kind_values"):
        op.drop_constraint(op.f(f"ck_barcodes_{name}"), "barcodes")
    op.drop_constraint("fk_barcodes_unit_of_item", "barcodes")
    for column in ("is_primary", "item_unit_id", "barcode_kind", "scan_key"):
        op.drop_column("barcodes", column)
