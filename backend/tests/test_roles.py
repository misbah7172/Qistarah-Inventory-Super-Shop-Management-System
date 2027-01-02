"""Phase 1 part 3a: DB-backed roles, permission catalogue, guards and data scope."""

import importlib.util
from datetime import date
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.domain.permissions import (
    ALL_PERMISSIONS,
    LEGACY_ROLE_MAP,
    SUPER_ADMIN,
    SUPER_ADMIN_ONLY,
    SYSTEM_ROLE_PERMISSIONS,
    SYSTEM_ROLES,
)
from app.main import app
from app.models.auth import User
from app.models.branch import Branch
from app.models.role import Role
from app.models.settings import AuditLog
from app.services.accounting_service import bootstrap_accounting_defaults
from app.services.role_service import get_role_by_code
from tests.conftest import login_client, make_user

MIGRATION = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "f4c9d2e5a380_phase27_roles.py"
)
LATER_SEED_MIGRATIONS = [
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "e5a1c9f3d728_phase46_offers.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "f7c2a8e4b615_phase47_prints.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "b3f7a1c9e264_phase42_checkout.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "d7e3b9a1f548_phase44_held_bills.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "b8f2c6d4a917_phase45_returns_exchange.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "a9d4e7b2c581_phase41_cash_drawers.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "a6d3e8f1b290_phase28_cost_redaction.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "b7e4f2a9c351_phase29_cost_bearing_permissions.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "f3a9c5d7e214_phase34_prices.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "c3e8a1f5d702_phase35_cashier_barcodes.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "a4e7c1d9b536_phase37_batches.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "c6d2f9a8e314_phase38_batch_correct.py",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "e2b7d4f1a693_phase39_stock_counts.py",
]


def _client(username: str) -> TestClient:
    """Signed-in client; a user created through the API first chooses their own password."""
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    if tc.get("/api/auth/me").json()["must_change_password"]:
        changed = tc.post(
            "/api/auth/change-password",
            json={"current_password": "StrongPass123!", "new_password": "OwnChoice456!"},
        )
        assert changed.status_code == 200, changed.text
        tc.headers["X-CSRF-Token"] = tc.cookies["qistarah_csrf"]
    return tc


def _role_id(db: Session, code: str) -> str:
    return str(get_role_by_code(db, code).id)


def _create_role(admin: TestClient, code: str, perms: list[str], **extra: Any) -> dict[str, Any]:
    resp = admin.post(
        "/api/roles", json={"code": code, "name": code.title(), "permissions": perms, **extra}
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


def _create_user(admin: TestClient, username: str, role_id: str) -> dict[str, Any]:
    resp = admin.post(
        "/api/users",
        json={
            "username": username,
            "email": f"{username}@qistarah.test",
            "full_name": username.title(),
            "password": "StrongPass123!",
            "role_id": role_id,
        },
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


def test_migration_seed_matches_catalogue_and_legacy_mapping() -> None:
    spec = importlib.util.spec_from_file_location("phase27_roles", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    literal = {row[0]: (row[4], set(row[5])) for row in module._SYSTEM_ROLES}
    # Later migrations add grants to system roles; the seed is phase 27 + their deltas.
    for path in LATER_SEED_MIGRATIONS:
        later_spec = importlib.util.spec_from_file_location(path.stem, path)
        assert later_spec is not None and later_spec.loader is not None
        later = importlib.util.module_from_spec(later_spec)
        later_spec.loader.exec_module(later)
        for role_code, permission in getattr(later, "_GRANTS", []):
            literal[role_code][1].add(permission)
        for role_code, permission in getattr(later, "_REVOKES", []):
            literal[role_code][1].remove(permission)
        if hasattr(later, "revocations"):
            perms_by_role = {code: perms for code, (_scope, perms) in literal.items()}
            for role_code, permission in later.revocations(perms_by_role):
                literal[role_code][1].discard(permission)
    assert {code: (scope, frozenset(perms)) for code, (scope, perms) in literal.items()} == {
        r.code: (r.data_scope.value, r.permissions) for r in SYSTEM_ROLES
    }
    assert module._LEGACY_ROLE_MAP == LEGACY_ROLE_MAP == {
        "admin": "super_admin",
        "inventory_manager": "branch_manager",
        "operator": "cashier",
        "viewer": "viewer",
    }
    assert SYSTEM_ROLE_PERMISSIONS[SUPER_ADMIN] == ALL_PERMISSIONS
    assert SYSTEM_ROLE_PERMISSIONS["owner_admin"] == ALL_PERMISSIONS - SUPER_ADMIN_ONLY
    for code, perms in SYSTEM_ROLE_PERMISSIONS.items():
        assert perms <= ALL_PERMISSIONS, code
        if code != SUPER_ADMIN:
            assert not perms & {"accounting:reopen_period", "roles:manage"}, code
    # branches:all <=> data scope 'all' on every seeded role.
    for seed in SYSTEM_ROLES:
        assert ("branches:all" in seed.permissions) == (seed.data_scope.value == "all"), seed.code
    assert {s.code for s in SYSTEM_ROLES if s.data_scope.value == "all"} == {
        SUPER_ADMIN,
        "owner_admin",
    }


def test_users_map_to_system_roles_and_me_exposes_role(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr", role=UserRole.INVENTORY_MANAGER)
    login_client(client, "mgr")
    me = client.get("/api/auth/me").json()
    assert me["user"]["role"]["code"] == "branch_manager"
    assert me["role"]["code"] == "branch_manager"
    assert me["role"]["data_scope"] == "assigned"
    assert set(me["role"]["limits"]) == {
        "max_line_discount_pct",
        "max_invoice_discount_pct",
        "max_discount_amount",
    }
    assert set(me["permissions"]) == SYSTEM_ROLE_PERMISSIONS["branch_manager"]
    assert me["default_branch_id"] is not None


def test_custom_role_grants_and_denies_exactly_and_changes_apply_next_request(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    role = _create_role(admin, "stock_viewer", ["branches:read", "inventory:read"])
    assert role["is_system"] is False and role["user_count"] == 0
    user = _create_user(admin, "sv1", role["id"])
    assert user["role"] == {"id": role["id"], "code": "stock_viewer", "name": "Stock_Viewer"}

    sv = _client("sv1")
    assert set(sv.get("/api/auth/me").json()["permissions"]) == {
        "branches:read",
        "inventory:read",
    }
    assert sv.get("/api/locations").status_code == 200
    assert sv.get("/api/accounting/accounts").status_code == 403
    assert sv.get("/api/users").status_code == 403

    # Grant accounting:read -> effective on the very next request; revoke -> 403 again.
    patched = admin.patch(
        f"/api/roles/{role['id']}",
        json={"permissions": ["branches:read", "inventory:read", "accounting:read"]},
    )
    assert patched.status_code == 200, patched.text
    assert sv.get("/api/accounting/accounts").status_code == 200
    assert (
        admin.patch(
            f"/api/roles/{role['id']}", json={"permissions": ["branches:read"]}
        ).status_code
        == 200
    )
    assert sv.get("/api/accounting/accounts").status_code == 403
    assert sv.get("/api/locations").status_code == 403

    actions = set(db_session.scalars(select(AuditLog.action)).all())
    assert {"role.create", "role.update"} <= actions


def test_unknown_permission_code_rejected(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    bad = admin.post(
        "/api/roles", json={"code": "bogus", "name": "Bogus", "permissions": ["nope:never"]}
    )
    assert bad.status_code == 422
    assert "nope:never" in bad.json()["detail"]
    role = _create_role(admin, "ok_role", ["items:read"])
    assert (
        admin.patch(
            f"/api/roles/{role['id']}", json={"permissions": ["items:read", "x:y"]}
        ).status_code
        == 422
    )
    # Duplicate code -> 409.
    assert (
        admin.post("/api/roles", json={"code": "ok_role", "name": "Again"}).status_code == 409
    )
    catalogue = admin.get("/api/permissions").json()
    codes = {p["code"] for m in catalogue for p in m["permissions"]}
    assert codes == ALL_PERMISSIONS
    assert any(p["sensitive"] for m in catalogue for p in m["permissions"])


def test_super_admin_role_is_immutable(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    sa_id = _role_id(db_session, SUPER_ADMIN)
    assert (
        admin.patch(f"/api/roles/{sa_id}", json={"permissions": ["items:read"]}).status_code
        == 409
    )
    assert admin.patch(f"/api/roles/{sa_id}", json={"data_scope": "assigned"}).status_code == 409
    assert admin.patch(f"/api/roles/{sa_id}", json={"is_active": False}).status_code == 409
    renamed = admin.patch(f"/api/roles/{sa_id}", json={"name": "Root"})
    assert renamed.status_code == 200
    assert set(renamed.json()["permissions"]) == ALL_PERMISSIONS
    assert admin.delete(f"/api/roles/{sa_id}").status_code == 409


def test_delete_and_deactivate_role_in_use(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    used = _create_role(admin, "used_role", ["items:read"])
    _create_user(admin, "holder", used["id"])
    assert admin.delete(f"/api/roles/{used['id']}").status_code == 409
    assert admin.patch(f"/api/roles/{used['id']}", json={"is_active": False}).status_code == 409
    # System roles cannot be deleted even when unused.
    assert admin.delete(f"/api/roles/{_role_id(db_session, 'accountant')}").status_code == 409

    unused = _create_role(admin, "unused_role", ["items:read"])
    assert admin.delete(f"/api/roles/{unused['id']}").status_code == 204
    assert admin.get(f"/api/roles/{unused['id']}").status_code == 404
    assert "role.delete" in set(db_session.scalars(select(AuditLog.action)).all())


def test_inactive_role_grants_nothing(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    role = _create_role(admin, "dormant", ["branches:read", "inventory:read"])
    _create_user(admin, "sleepy", role["id"])
    sleepy = _client("sleepy")
    assert sleepy.get("/api/locations").status_code == 200

    # Deactivation is blocked through the API while held; simulate a legacy inactive role.
    row = db_session.get(Role, get_role_by_code(db_session, "dormant").id)
    assert row is not None
    row.is_active = False
    db_session.commit()
    assert sleepy.get("/api/locations").status_code == 403
    me = sleepy.get("/api/auth/me").json()
    assert me["permissions"] == [] and me["role"]["is_active"] is False
    # And nobody can be given an inactive role.
    other = admin.post(
        "/api/users",
        json={
            "username": "late",
            "email": "late@qistarah.test",
            "full_name": "Late",
            "password": "StrongPass123!",
            "role_id": role["id"],
        },
    )
    assert other.status_code == 422


def test_last_super_admin_cannot_be_demoted_or_deactivated(
    client: TestClient, db_session: Session
) -> None:
    root = make_user(db_session, username="root1", role=UserRole.ADMIN)
    r1 = _client("root1")
    viewer_id = _role_id(db_session, "viewer")
    assert r1.patch(f"/api/users/{root.id}", json={"role_id": viewer_id}).status_code == 409

    root2 = make_user(db_session, username="root2", role=SUPER_ADMIN)
    r2 = _client("root2")
    # With a second super admin the first can be deactivated ...
    assert r2.patch(f"/api/users/{root.id}", json={"is_active": False}).status_code == 200
    # ... and now root2 is the last one: cannot demote themself.
    assert r2.patch(f"/api/users/{root2.id}", json={"role_id": viewer_id}).status_code == 409
    # Reactivate root1, then root2 can be demoted (role change audited).
    assert r2.patch(f"/api/users/{root.id}", json={"is_active": True}).status_code == 200
    demoted = r2.patch(f"/api/users/{root2.id}", json={"role_id": viewer_id})
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"]["code"] == "viewer"
    assert "user.role_change" in set(db_session.scalars(select(AuditLog.action)).all())


def test_privilege_escalation_is_forbidden(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="root1", role=UserRole.ADMIN)
    root = _client("root1")
    user_admin = _create_role(
        root, "user_admin", ["branches:read", "users:manage", "items:read"]
    )
    _create_user(root, "uadm", user_admin["id"])
    ua = _client("uadm")
    # users:manage may list roles and the catalogue (role picker) but not edit roles.
    assert ua.get("/api/roles").status_code == 200
    assert ua.get("/api/permissions").status_code == 200
    assert ua.post("/api/roles", json={"code": "x_role", "name": "X"}).status_code == 403

    assert _post_user(ua, "u_sa", _role_id(db_session, SUPER_ADMIN)) == 403
    assert _post_user(ua, "u_cash", _role_id(db_session, "cashier")) == 403
    tiny = _create_role(root, "tiny", ["items:read"])
    assert _post_user(ua, "u_tiny", tiny["id"]) == 201

    # Cannot touch a user who outranks them (no password reset / deactivation of root).
    root_id = db_session.scalar(select(User.id).where(User.username == "root1"))
    assert ua.patch(f"/api/users/{root_id}", json={"password": "Hijack12345!"}).status_code == (
        403
    )

    # owner_admin holds users:manage but may not grant super_admin.
    make_user(db_session, username="owner1", role="owner_admin")
    owner = _client("owner1")
    assert _post_user(owner, "u_sa2", _role_id(db_session, SUPER_ADMIN)) == 403
    assert _post_user(owner, "u_bm", _role_id(db_session, "branch_manager")) == 201

    # A role manager cannot add permissions they do not hold to a role.
    role_admin = _create_role(root, "role_admin", ["branches:read", "roles:manage"])
    _create_user(root, "radm", role_admin["id"])
    ra = _client("radm")
    assert (
        ra.post(
            "/api/roles", json={"code": "poster", "name": "P", "permissions": ["accounting:post"]}
        ).status_code
        == 403
    )
    assert (
        ra.patch(f"/api/roles/{tiny['id']}", json={"permissions": ["items:read", "sales:post"]})
        .status_code
        == 403
    )


def _post_user(tc: TestClient, username: str, role_id: str) -> int:
    return tc.post(
        "/api/users",
        json={
            "username": username,
            "email": f"{username}@qistarah.test",
            "full_name": username.title(),
            "password": "StrongPass123!",
            "role_id": role_id,
        },
    ).status_code


def test_data_scope_single_blocks_switching_and_all_needs_branches_all(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    # data_scope 'all' needs branches:all on the role.
    assert (
        admin.post(
            "/api/roles",
            json={"code": "wide", "name": "Wide", "data_scope": "all", "permissions": []},
        ).status_code
        == 422
    )

    b2 = admin.post("/api/branches", json={"code": "B2", "name": "Branch Two"})
    assert b2.status_code == 201, b2.text
    ho = db_session.scalar(select(Branch).where(Branch.is_head_office.is_(True)))
    assert ho is not None
    single = _create_role(
        admin, "counter_only", ["branches:read", "inventory:read"], data_scope="single"
    )
    clerk = _create_user(admin, "clerk1", single["id"])
    assigned = admin.put(
        f"/api/branches/users/{clerk['id']}",
        json={"branch_ids": [str(ho.id), b2.json()["id"]], "default_branch_id": str(ho.id)},
    )
    assert assigned.status_code == 200, assigned.text

    c = _client("clerk1")
    me = c.get("/api/auth/me").json()
    assert [b["id"] for b in me["branches"]] == [str(ho.id)]
    assert c.get("/api/locations", headers={"X-Branch-Id": str(ho.id)}).status_code == 200
    assert c.get("/api/locations", headers={"X-Branch-Id": b2.json()["id"]}).status_code == 403
    assert c.get("/api/locations", headers={"X-Branch-Id": "all"}).status_code == 403

    # Same assignments with the 'assigned' scope may switch to B2.
    assert (
        admin.patch(f"/api/roles/{single['id']}", json={"data_scope": "assigned"}).status_code
        == 200
    )
    assert c.get("/api/locations", headers={"X-Branch-Id": b2.json()["id"]}).status_code == 200


def test_reopen_period_requires_reopen_permission(
    client: TestClient, db_session: Session
) -> None:
    bootstrap_accounting_defaults(db_session)
    make_user(db_session, username="root1", role=UserRole.ADMIN)
    make_user(db_session, username="owner1", role="owner_admin")
    root = _client("root1")
    owner = _client("owner1")
    today = date.today()
    fys = root.get("/api/accounting/fiscal-years").json()
    period = next(
        p
        for fy in fys
        for p in fy["periods"]
        if date.fromisoformat(p["start_date"]) <= today <= date.fromisoformat(p["end_date"])
    )
    body = {"reason": "Month-end close"}
    assert (
        owner.post(f"/api/accounting/periods/{period['id']}/close", json=body).status_code == 200
    )
    assert (
        owner.post(f"/api/accounting/periods/{period['id']}/reopen", json=body).status_code
        == 403
    )
    assert (
        root.post(f"/api/accounting/periods/{period['id']}/reopen", json=body).status_code == 200
    )


def test_branches_all_requires_scope_all(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    for scope in ("assigned", "single"):
        resp = admin.post(
            "/api/roles",
            json={
                "code": f"group_{scope}",
                "name": "Group",
                "data_scope": scope,
                "permissions": ["branches:read", "branches:all"],
            },
        )
        assert resp.status_code == 422, resp.text
    ok = _create_role(admin, "group_ok", ["branches:read", "branches:all"], data_scope="all")
    # Dropping the scope while keeping branches:all is rejected too.
    assert admin.patch(f"/api/roles/{ok['id']}", json={"data_scope": "assigned"}).status_code == 422


def test_role_manager_bounds(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="root1", role=UserRole.ADMIN)
    root = _client("root1")
    mgr_role = _create_role(
        root,
        "role_mgr",
        ["branches:read", "items:read", "roles:manage"],
        max_line_discount_pct="5",
    )
    _create_user(root, "rmgr", mgr_role["id"])
    rm = _client("rmgr")

    # Cannot edit the role they hold: scope change or raising own limits.
    assert rm.patch(f"/api/roles/{mgr_role['id']}", json={"data_scope": "single"}).status_code == (
        403
    )
    assert (
        rm.patch(f"/api/roles/{mgr_role['id']}", json={"max_line_discount_pct": "50"}).status_code
        == 403
    )
    # Cannot edit or delete a role that outranks them (strip perms from owner_admin).
    owner_id = _role_id(db_session, "owner_admin")
    assert rm.patch(f"/api/roles/{owner_id}", json={"permissions": ["items:read"]}).status_code == (
        403
    )
    big = _create_role(root, "big_custom", ["branches:read", "items:read", "items:write"])
    assert rm.delete(f"/api/roles/{big['id']}").status_code == 403

    # Limits and scope cannot exceed their own role's.
    assert (
        rm.post(
            "/api/roles",
            json={"code": "disc_hi", "name": "Hi", "permissions": ["items:read"],
                  "max_line_discount_pct": "10"},
        ).status_code
        == 403
    )
    # No limit (None) = unlimited, which is wider than 5%.
    assert (
        rm.post(
            "/api/roles", json={"code": "disc_none", "name": "None", "permissions": ["items:read"]}
        ).status_code
        == 403
    )
    low = rm.post(
        "/api/roles",
        json={"code": "disc_lo", "name": "Lo", "permissions": ["items:read"],
              "max_line_discount_pct": "3", "max_invoice_discount_pct": "0",
              "max_discount_amount": "0"},
    )
    assert low.status_code == 201, low.text
    # Raising a subordinate role's limit beyond their own, or clearing it, is a grant.
    assert (
        rm.patch(f"/api/roles/{low.json()['id']}", json={"max_line_discount_pct": "6"}).status_code
        == 403
    )
    assert (
        rm.patch(f"/api/roles/{low.json()['id']}", json={"max_line_discount_pct": None}).status_code
        == 403
    )
    assert (
        rm.patch(f"/api/roles/{low.json()['id']}", json={"max_line_discount_pct": "4"}).status_code
        == 200
    )


def test_peers_cannot_take_each_other_over(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="root1", role=UserRole.ADMIN)
    owner_a = make_user(db_session, username="owner_a", role="owner_admin")
    owner_b = make_user(db_session, username="owner_b", role="owner_admin")
    cashier = make_user(db_session, username="cash1", role="cashier")
    a = _client("owner_a")
    assert (
        a.patch(f"/api/users/{owner_b.id}", json={"password": "Hijack12345!"}).status_code == 403
    )
    assert a.patch(f"/api/users/{owner_b.id}", json={"is_active": False}).status_code == 403
    # Strict subordinates and their own account remain manageable.
    assert a.patch(f"/api/users/{cashier.id}", json={"password": "NewPass12345!"}).status_code == (
        200
    )
    assert a.patch(f"/api/users/{owner_a.id}", json={"full_name": "Owner A"}).status_code == 200

    # Branch assignment follows the same rule: owner_admin cannot re-branch the super admin.
    root_id = db_session.scalar(select(User.id).where(User.username == "root1"))
    ho = db_session.scalar(select(Branch).where(Branch.is_head_office.is_(True)))
    assert ho is not None
    body = {"branch_ids": [str(ho.id)], "default_branch_id": str(ho.id)}
    assert a.put(f"/api/branches/users/{root_id}", json=body).status_code == 403
    assert a.put(f"/api/branches/users/{cashier.id}", json=body).status_code == 200


def test_cannot_assign_role_with_wider_scope(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="root1", role=UserRole.ADMIN)
    root = _client("root1")
    narrow = _create_role(
        root, "narrow_admin", ["branches:read", "users:manage", "items:read"], data_scope="single"
    )
    peer = _create_role(root, "assigned_reader", ["items:read"], data_scope="assigned")
    _create_user(root, "nadm", narrow["id"])
    n = _client("nadm")
    assert _post_user(n, "wider1", peer["id"]) == 403
    same = _create_role(root, "single_reader", ["items:read"], data_scope="single")
    assert _post_user(n, "same1", same["id"]) == 201
