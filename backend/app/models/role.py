"""DB-backed roles and their permission assignments (catalogue lives in domain/permissions)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.enums import RoleDataScope


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Role(Base):
    """A named bundle of permission codes plus branch data scope and discount limits."""

    __tablename__ = "roles"
    __table_args__ = (
        CheckConstraint(
            "data_scope IN ('all', 'assigned', 'single')", name="ck_roles_data_scope"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    name_bn: Mapped[str | None] = mapped_column(String(128), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    data_scope: Mapped[str] = mapped_column(
        String(16), nullable=False, default=RoleDataScope.ASSIGNED.value
    )
    max_line_discount_pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)
    max_invoice_discount_pct: Mapped[Decimal | None] = mapped_column(
        Numeric(7, 4), nullable=True
    )
    max_discount_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    # A login of a user with this role signs out their other devices.
    single_active_session: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    permissions: Mapped[list["RolePermission"]] = relationship(
        back_populates="role",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="RolePermission.permission",
    )

    @property
    def permission_codes(self) -> frozenset[str]:
        """Assigned codes regardless of the role's active flag."""
        return frozenset(p.permission for p in self.permissions)

    @property
    def effective_permissions(self) -> frozenset[str]:
        """Codes the role grants right now: none while the role is inactive."""
        return self.permission_codes if self.is_active else frozenset()


class RolePermission(Base):
    """One permission code assigned to a role."""

    __tablename__ = "role_permissions"

    role_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(64), primary_key=True)

    role: Mapped[Role] = relationship(back_populates="permissions")
