"""DB-backed roles: CRUD, permission validation, assignment guards and system-role sync.

Rules (ROADMAP 1.2):
- Permission codes must exist in ``PERMISSION_CATALOG`` (422).
- The ``super_admin`` role's permissions, data scope and active flag are immutable (409); it
  always holds the full catalogue (``ensure_system_roles`` tops it up on startup).
- System roles cannot be deleted; a role held by users cannot be deleted or deactivated (409).
- At least one active user holding the active ``super_admin`` role must remain (409).
- Privilege escalation: an actor may only grant permissions they hold themselves, and only a
  super admin may grant the super_admin role (403).
- ``data_scope = all`` and the ``branches:all`` permission go together (422 otherwise).
- Bounds (non-super-admin actors): a role manager cannot edit the role they hold, cannot edit
  or delete a role holding permissions they lack, and cannot widen a role's data scope or
  discount limits beyond their own role's (403). User managers may only manage users whose
  permissions are a strict subset of their own (403).
"""

import uuid
from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.enums import RoleDataScope
from app.domain.permissions import (
    PERMISSION_CATALOG,
    SUPER_ADMIN,
    SYSTEM_ROLES,
    cost_bearing_without_costs,
    unknown_permissions,
)
from app.models.auth import User
from app.models.role import Role, RolePermission
from app.schemas.roles import (
    AuthRoleOut,
    PermissionDefOut,
    PermissionModuleOut,
    RoleCreateRequest,
    RoleLimitsOut,
    RoleOut,
    RoleUpdateRequest,
)
from app.services.audit_service import record_audit

BRANCHES_ALL = "branches:all"

_SCOPE_RANK = {
    RoleDataScope.SINGLE.value: 0,
    RoleDataScope.ASSIGNED.value: 1,
    RoleDataScope.ALL.value: 2,
}
LIMIT_FIELDS = ("max_line_discount_pct", "max_invoice_discount_pct", "max_discount_amount")

_AUDITED_FIELDS = (
    "name",
    "name_bn",
    "description",
    "is_active",
    "data_scope",
    "max_line_discount_pct",
    "max_invoice_discount_pct",
    "max_discount_amount",
    "single_active_session",
)


def lock_role_assignments(db: Session) -> None:
    """Serialize role edits and user role/active changes (last-super-admin and in-use checks).

    Two concurrent demotions of the last two super admins would otherwise both see "one other
    super admin remains" and both succeed.
    """
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_role_assignment'))"))


# ----------------------------------------------------------------------------- lookups


def get_role(db: Session, role_id: uuid.UUID) -> Role:
    role = db.get(Role, role_id)
    if role is None:
        raise NotFoundError("Role not found")
    return role


def get_role_by_code(db: Session, code: str) -> Role:
    role = db.scalar(select(Role).where(Role.code == code))
    if role is None:
        raise NotFoundError(f"Role '{code}' not found")
    return role


def _user_counts(db: Session) -> dict[uuid.UUID, int]:
    rows = db.execute(select(User.role_id, func.count(User.id)).group_by(User.role_id)).all()
    return {role_id: int(count) for role_id, count in rows}


def _users_holding(db: Session, role_id: uuid.UUID) -> int:
    return int(
        db.scalar(select(func.count(User.id)).where(User.role_id == role_id)) or 0
    )


def role_out(role: Role, user_count: int) -> RoleOut:
    return RoleOut(
        id=role.id,
        code=role.code,
        name=role.name,
        name_bn=role.name_bn,
        description=role.description,
        is_system=role.is_system,
        is_active=role.is_active,
        data_scope=RoleDataScope(role.data_scope),
        max_line_discount_pct=role.max_line_discount_pct,
        max_invoice_discount_pct=role.max_invoice_discount_pct,
        max_discount_amount=role.max_discount_amount,
        single_active_session=role.single_active_session,
        permissions=sorted(role.permission_codes),
        user_count=user_count,
        created_at=role.created_at,
        updated_at=role.updated_at,
    )


def auth_role_out(role: Role) -> AuthRoleOut:
    return AuthRoleOut(
        id=role.id,
        code=role.code,
        name=role.name,
        data_scope=RoleDataScope(role.data_scope),
        is_active=role.is_active,
        limits=RoleLimitsOut(
            max_line_discount_pct=role.max_line_discount_pct,
            max_invoice_discount_pct=role.max_invoice_discount_pct,
            max_discount_amount=role.max_discount_amount,
        ),
    )


def list_roles(db: Session) -> list[RoleOut]:
    counts = _user_counts(db)
    roles = db.scalars(select(Role).order_by(Role.is_system.desc(), Role.name)).all()
    return [role_out(r, counts.get(r.id, 0)) for r in roles]


def get_role_out(db: Session, role_id: uuid.UUID) -> RoleOut:
    role = get_role(db, role_id)
    return role_out(role, _users_holding(db, role.id))


def permission_catalog_grouped() -> list[PermissionModuleOut]:
    modules: dict[str, list[PermissionDefOut]] = {}
    for code, d in PERMISSION_CATALOG.items():
        modules.setdefault(d.module, []).append(
            PermissionDefOut(
                code=code,
                module=d.module,
                action=d.action,
                label_en=d.label_en,
                label_bn=d.label_bn,
                sensitive=d.sensitive,
            )
        )
    return [PermissionModuleOut(module=m, permissions=perms) for m, perms in modules.items()]


# ----------------------------------------------------------------------------- validation


def _clean_permissions(codes: Iterable[str]) -> frozenset[str]:
    clean = frozenset(c.strip() for c in codes)
    unknown = unknown_permissions(clean)
    if unknown:
        raise ValidationDomainError(f"Unknown permission code(s): {', '.join(unknown)}")
    return clean


def _validate_scope(data_scope: str, permissions: frozenset[str]) -> None:
    """``branches:all`` and data scope ``all`` are equivalent: one requires the other."""
    is_all = data_scope == RoleDataScope.ALL.value
    if is_all and BRANCHES_ALL not in permissions:
        raise ValidationDomainError(
            "Data scope 'all' requires the 'branches:all' permission on the role"
        )
    if not is_all and BRANCHES_ALL in permissions:
        raise ValidationDomainError(
            "The 'branches:all' permission requires data scope 'all' on the role"
        )


def _validate_cost_bearing(permissions: frozenset[str]) -> None:
    """Vendor bills, purchase returns, recurring templates and PO advances carry purchase
    prices that are not field-redacted, so their permissions require ``costs:read``."""
    missing = cost_bearing_without_costs(permissions)
    if missing:
        raise ValidationDomainError(
            f"Permission(s) {', '.join(missing)} show vendor purchase prices and require "
            "'costs:read' on the same role: add 'costs:read' or remove them"
        )


def _limit_wider(new: Decimal | None, old: Decimal | None) -> bool:
    """True when limit ``new`` allows more than ``old`` (``None`` = unlimited)."""
    if new is None:
        return old is not None
    if old is None:
        return False
    return new > old


def _assert_within_actor_bounds(
    actor: User,
    *,
    new_scope: str,
    new_limits: dict[str, Decimal | None],
    old_scope: str | None,
    old_limits: dict[str, Decimal | None] | None,
) -> None:
    """Widening a role's data scope or discount limits is a grant: the actor's own role must
    be at least as wide. ``old_*`` = None means a new role (everything counts as granted)."""
    if _is_super_admin(actor):
        return
    own = actor.role
    widened_scope = old_scope is None or _SCOPE_RANK[new_scope] > _SCOPE_RANK[old_scope]
    if widened_scope and _SCOPE_RANK[new_scope] > _SCOPE_RANK[own.data_scope]:
        raise ForbiddenError("You cannot grant a data scope wider than your own role's")
    for field in LIMIT_FIELDS:
        new = new_limits[field]
        old = Decimal("0") if old_limits is None else old_limits[field]
        if _limit_wider(new, old) and _limit_wider(new, getattr(own, field)):
            raise ForbiddenError(
                f"You cannot set {field.replace('_', ' ')} above your own role's limit"
            )


def _assert_can_edit_role(actor: User, role: Role) -> None:
    """Non-super-admins cannot edit their own role or a role that outranks them."""
    if _is_super_admin(actor):
        return
    if actor.role_id == role.id:
        raise ForbiddenError("You cannot edit the role you hold yourself")
    if role.permission_codes - actor.effective_permissions:
        raise ForbiddenError("You cannot change a role holding permissions you do not hold")


def _is_super_admin(user: User) -> bool:
    return user.role.code == SUPER_ADMIN and user.role.is_active


def _assert_can_grant(actor: User, permissions: frozenset[str]) -> None:
    missing = sorted(permissions - actor.effective_permissions)
    if missing:
        raise ForbiddenError(
            "You cannot grant permissions you do not hold yourself: " + ", ".join(missing)
        )


def assert_can_assign_role(actor: User | None, role: Role) -> None:
    """Privilege-escalation guard for giving ``role`` to a user (``None`` = system/CLI)."""
    if not role.is_active:
        raise ValidationDomainError(f"Role '{role.name}' is inactive")
    if actor is None:
        return
    if _is_super_admin(actor):
        return
    if role.code == SUPER_ADMIN:
        raise ForbiddenError("Only a super admin can grant the super admin role")
    _assert_can_grant(actor, role.permission_codes)
    _assert_within_actor_bounds(
        actor,
        new_scope=role.data_scope,
        new_limits={f: getattr(role, f) for f in LIMIT_FIELDS},
        old_scope=None,
        old_limits=None,
    )


def assert_can_manage_user(actor: User, target: User) -> None:
    """Non-super-admins may only manage (reset password, deactivate, re-role, re-branch) users
    whose permissions are a strict subset of their own, so peers cannot take each other over.
    Editing one's own account stays allowed (self-deactivation is blocked separately)."""
    if _is_super_admin(actor) or actor.id == target.id:
        return
    target_perms = target.role.permission_codes
    if target.role.code == SUPER_ADMIN or not target_perms < actor.effective_permissions:
        raise ForbiddenError(
            "You can only manage users whose permissions are a strict subset of yours"
        )


def _active_super_admin_count(db: Session, *, exclude_user_id: uuid.UUID | None) -> int:
    stmt = (
        select(func.count(User.id))
        .join(Role, Role.id == User.role_id)
        .where(Role.code == SUPER_ADMIN, Role.is_active.is_(True), User.is_active.is_(True))
    )
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    return int(db.scalar(stmt) or 0)


def ensure_super_admin_remains(
    db: Session, user: User, *, new_role: Role | None, new_is_active: bool | None
) -> None:
    """409 when the change would leave no active user holding the active super_admin role.

    Callers must hold ``lock_role_assignments`` for the rest of the transaction.
    """
    if not (_is_super_admin(user) and user.is_active):
        return
    role_after = new_role if new_role is not None else user.role
    active_after = user.is_active if new_is_active is None else new_is_active
    if role_after.code == SUPER_ADMIN and active_after:
        return
    if _active_super_admin_count(db, exclude_user_id=user.id) == 0:
        raise ConflictError("At least one active super admin must remain")


# ----------------------------------------------------------------------------- mutations


def _set_permissions(role: Role, permissions: frozenset[str]) -> tuple[list[str], list[str]]:
    current = role.permission_codes
    added = sorted(permissions - current)
    removed = sorted(current - permissions)
    if removed:
        role.permissions = [p for p in role.permissions if p.permission not in removed]
    for code in added:
        role.permissions.append(RolePermission(permission=code))
    return added, removed


def create_role(db: Session, payload: RoleCreateRequest, *, actor: User) -> RoleOut:
    lock_role_assignments(db)
    if db.scalar(select(Role.id).where(Role.code == payload.code)) is not None:
        raise ConflictError(f"A role with code '{payload.code}' already exists")
    permissions = _clean_permissions(payload.permissions)
    _validate_scope(payload.data_scope.value, permissions)
    _validate_cost_bearing(permissions)
    _assert_can_grant(actor, permissions)
    _assert_within_actor_bounds(
        actor,
        new_scope=payload.data_scope.value,
        new_limits={f: getattr(payload, f) for f in LIMIT_FIELDS},
        old_scope=None,
        old_limits=None,
    )

    role = Role(
        code=payload.code,
        name=payload.name,
        name_bn=payload.name_bn,
        description=payload.description,
        is_system=False,
        is_active=payload.is_active,
        data_scope=payload.data_scope.value,
        max_line_discount_pct=payload.max_line_discount_pct,
        max_invoice_discount_pct=payload.max_invoice_discount_pct,
        max_discount_amount=payload.max_discount_amount,
        single_active_session=payload.single_active_session,
        created_by=actor.id,
        updated_by=actor.id,
    )
    role.permissions = [RolePermission(permission=c) for c in sorted(permissions)]
    db.add(role)
    db.flush()
    record_audit(
        db,
        actor_id=actor.id,
        action="role.create",
        entity_type="role",
        entity_id=str(role.id),
        details={
            "code": role.code,
            "data_scope": role.data_scope,
            "single_active_session": role.single_active_session,
            "permissions": sorted(permissions),
        },
    )
    db.commit()
    db.refresh(role)
    return role_out(role, 0)


def update_role(
    db: Session, role_id: uuid.UUID, payload: RoleUpdateRequest, *, actor: User
) -> RoleOut:
    lock_role_assignments(db)
    role = db.scalar(select(Role).where(Role.id == role_id).with_for_update())
    if role is None:
        raise NotFoundError("Role not found")
    _assert_can_edit_role(actor, role)
    fields = payload.model_fields_set

    if role.code == SUPER_ADMIN:
        if payload.permissions is not None and frozenset(payload.permissions) != (
            role.permission_codes
        ):
            raise ConflictError("The super admin role's permissions cannot be changed")
        if "data_scope" in fields and payload.data_scope != RoleDataScope(role.data_scope):
            raise ConflictError("The super admin role's data scope cannot be changed")
        if payload.is_active is False:
            raise ConflictError("The super admin role cannot be deactivated")

    new_permissions = (
        _clean_permissions(payload.permissions)
        if payload.permissions is not None
        else role.permission_codes
    )
    new_scope = (
        payload.data_scope.value
        if "data_scope" in fields and payload.data_scope is not None
        else role.data_scope
    )
    _validate_scope(new_scope, new_permissions)
    # Applies on every edit, so a pre-rule role is fixed the next time it is saved;
    # deactivating such a role (it then grants nothing) stays possible.
    if payload.is_active is not False:
        _validate_cost_bearing(new_permissions)
    _assert_can_grant(actor, new_permissions - role.permission_codes)
    old_limits = {f: getattr(role, f) for f in LIMIT_FIELDS}
    new_limits = {f: (getattr(payload, f) if f in fields else old_limits[f]) for f in LIMIT_FIELDS}
    _assert_within_actor_bounds(
        actor,
        new_scope=new_scope,
        new_limits=new_limits,
        old_scope=role.data_scope,
        old_limits=old_limits,
    )

    holders = _users_holding(db, role.id)
    if payload.is_active is False and role.is_active and holders:
        raise ConflictError(
            f"Role '{role.name}' is held by {holders} user(s); reassign them before deactivating"
        )

    before = {f: getattr(role, f) for f in _AUDITED_FIELDS}
    if "name" in fields and payload.name is not None:
        role.name = payload.name
    for nullable in (
        "name_bn",
        "description",
        "max_line_discount_pct",
        "max_invoice_discount_pct",
        "max_discount_amount",
    ):
        if nullable in fields:
            setattr(role, nullable, getattr(payload, nullable))
    if payload.is_active is not None:
        role.is_active = payload.is_active
    if payload.single_active_session is not None:
        role.single_active_session = payload.single_active_session
    role.data_scope = new_scope
    added, removed = _set_permissions(role, new_permissions)
    role.updated_by = actor.id

    changes: dict[str, object] = {
        f: {"from": str(before[f]), "to": str(getattr(role, f))}
        for f in _AUDITED_FIELDS
        if before[f] != getattr(role, f)
    }
    if added:
        changes["permissions_added"] = added
    if removed:
        changes["permissions_removed"] = removed
    record_audit(
        db,
        actor_id=actor.id,
        action="role.update",
        entity_type="role",
        entity_id=str(role.id),
        details={"code": role.code, **changes},
    )
    db.commit()
    db.refresh(role)
    return role_out(role, holders)


def delete_role(db: Session, role_id: uuid.UUID, *, actor: User) -> None:
    lock_role_assignments(db)
    role = db.scalar(select(Role).where(Role.id == role_id).with_for_update())
    if role is None:
        raise NotFoundError("Role not found")
    _assert_can_edit_role(actor, role)
    if role.is_system:
        raise ConflictError("System roles cannot be deleted")
    holders = _users_holding(db, role.id)
    if holders:
        raise ConflictError(
            f"Role '{role.name}' is held by {holders} user(s); reassign them before deleting"
        )
    record_audit(
        db,
        actor_id=actor.id,
        action="role.delete",
        entity_type="role",
        entity_id=str(role.id),
        details={"code": role.code, "permissions": sorted(role.permission_codes)},
    )
    db.delete(role)
    db.commit()


# ----------------------------------------------------------------------------- system roles


def ensure_system_roles(db: Session) -> None:
    """Create missing system roles from the seed and keep super_admin = full catalogue.

    Other system roles are editable, so their existing permissions are left alone.
    """
    existing = {r.code: r for r in db.scalars(select(Role)).all()}
    changed = False
    for seed in SYSTEM_ROLES:
        role = existing.get(seed.code)
        if role is None:
            role = Role(
                code=seed.code,
                name=seed.name,
                name_bn=seed.name_bn,
                description=seed.description,
                is_system=True,
                is_active=True,
                data_scope=seed.data_scope.value,
                single_active_session=seed.single_active_session,
                max_line_discount_pct=seed.max_discount_pct,
                max_invoice_discount_pct=seed.max_discount_pct,
            )
            role.permissions = [RolePermission(permission=c) for c in sorted(seed.permissions)]
            db.add(role)
            changed = True
        elif seed.code == SUPER_ADMIN and role.permission_codes != seed.permissions:
            added, removed = _set_permissions(role, seed.permissions)
            db.flush()
            record_audit(
                db,
                actor_id=None,
                action="role.system_sync",
                entity_type="role",
                entity_id=str(role.id),
                details={
                    "code": role.code,
                    "permissions_added": added,
                    "permissions_removed": removed,
                },
            )
            changed = True
    if changed:
        db.commit()
