"""phase 25: branches, user branches, location branch

Revision ID: d1a5b7c3e260
Revises: c7e2a9f4d150
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d1a5b7c3e260"
down_revision: str | None = "c7e2a9f4d150"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "branches",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(16), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("name_bn", sa.String(128), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("phone", sa.String(48), nullable=True),
        sa.Column("invoice_prefix", sa.String(16), nullable=True),
        sa.Column("vat_bin", sa.String(32), nullable=True),
        sa.Column("price_lock", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_head_office", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_branches"),
        sa.UniqueConstraint("code", name="uq_branches_code"),
        sa.UniqueConstraint("invoice_prefix", name="uq_branches_invoice_prefix"),
    )
    op.create_index(
        "uq_branches_single_head_office",
        "branches",
        ["is_head_office"],
        unique=True,
        postgresql_where=sa.text("is_head_office"),
    )

    op.create_table(
        "user_branches",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_user_branches_user_id_users"),
            nullable=False,
        ),
        sa.Column(
            "branch_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "branches.id", ondelete="RESTRICT", name="fk_user_branches_branch_id_branches"
            ),
            nullable=False,
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("user_id", "branch_id", name="pk_user_branches"),
    )
    op.create_index(
        "uq_user_branches_single_default",
        "user_branches",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_index("ix_user_branches_branch_id", "user_branches", ["branch_id"])

    # Head office: every existing record lives in this single branch.
    op.execute(
        "INSERT INTO branches (id, code, name, is_head_office, is_active) "
        "VALUES (gen_random_uuid(), 'HO', 'Head Office', true, true)"
    )

    op.add_column("locations", sa.Column("branch_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute(
        "UPDATE locations SET branch_id = (SELECT id FROM branches WHERE code = 'HO')"
    )
    op.alter_column("locations", "branch_id", nullable=False)
    op.create_foreign_key(
        "fk_locations_branch_id_branches",
        "locations",
        "branches",
        ["branch_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_locations_branch_id", "locations", ["branch_id"])

    op.execute(
        "INSERT INTO user_branches (user_id, branch_id, is_default) "
        "SELECT u.id, b.id, true FROM users u CROSS JOIN branches b WHERE b.code = 'HO'"
    )


def downgrade() -> None:
    op.drop_index("ix_locations_branch_id", table_name="locations")
    op.drop_constraint("fk_locations_branch_id_branches", "locations", type_="foreignkey")
    op.drop_column("locations", "branch_id")
    op.drop_index("ix_user_branches_branch_id", table_name="user_branches")
    op.drop_index("uq_user_branches_single_default", table_name="user_branches")
    op.drop_table("user_branches")
    op.drop_index("uq_branches_single_head_office", table_name="branches")
    op.drop_table("branches")
