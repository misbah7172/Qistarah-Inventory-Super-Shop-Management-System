"""Phase 1 slice 1: branch master, user-branch assignments, X-Branch-Id scope, location branch."""

import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import MovementType, UserRole
from app.main import app
from app.models.branch import Branch, UserBranch
from app.models.catalogue import InventoryItem, Location
from app.models.settings import AuditLog
from app.services.inventory_service import apply_stock_movement
from app.services.role_service import get_role_by_code
from tests.conftest import login_client, make_user


def _client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


def _head_office(db: Session) -> Branch:
    branch = db.scalar(select(Branch).where(Branch.is_head_office.is_(True)))
    assert branch is not None
    return branch


def _create_branch(tc: TestClient, code: str, **extra: object) -> dict:
    resp = tc.post("/api/branches", json={"code": code, "name": f"Branch {code}", **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()


# --------------------------------------------------------------------------- BranchScope unit


def test_branch_scope_unit_behaviour() -> None:
    from sqlalchemy import column
    from sqlalchemy import select as sa_select

    b1, b2, b3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    col = column("branch_id")
    base = sa_select(col)

    single = BranchScope(active_branch_id=b1, allowed_ids=frozenset({b1, b2}), is_group=False)
    assert single.require_write_branch() == b1
    assert "branch_id = " in str(single.filter(base, col))
    single.assert_visible(b1)
    with pytest.raises(NotFoundError):
        single.assert_visible(b2)  # allowed but not the active branch

    group_all = BranchScope(active_branch_id=None, allowed_ids=frozenset({b1}), is_group=True)
    assert group_all.is_all
    assert "WHERE" not in str(group_all.filter(base, col))
    group_all.assert_visible(b3)
    with pytest.raises(ValidationDomainError):
        group_all.require_write_branch()

    restricted_all = BranchScope(
        active_branch_id=None, allowed_ids=frozenset({b1, b2}), is_group=False
    )
    assert " IN " in str(restricted_all.filter(base, col))
    restricted_all.assert_visible(b2)
    with pytest.raises(NotFoundError):
        restricted_all.assert_visible(b3)


# --------------------------------------------------------------------------- seeding / defaults


def test_head_office_seeded_and_new_users_default_to_it(
    client: TestClient, db_session: Session
) -> None:
    ho = _head_office(db_session)
    assert ho.code == "HO" and ho.name == "Head Office" and ho.is_active

    main = db_session.scalar(select(Location).where(Location.code == "MAIN"))
    assert main is not None and main.branch_id == ho.id

    user = make_user(db_session, username="clerk1", role=UserRole.OPERATOR)
    rows = db_session.scalars(select(UserBranch).where(UserBranch.user_id == user.id)).all()
    assert [(r.branch_id, r.is_default) for r in rows] == [(ho.id, True)]

    # Admin creates a user through the API -> also defaulted to HO.
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    resp = admin.post(
        "/api/users",
        json={
            "username": "clerk2",
            "email": "clerk2@qistarah.test",
            "full_name": "Clerk Two",
            "password": "StrongPass123!",
            "role_id": str(get_role_by_code(db_session, "viewer").id),
        },
    )
    assert resp.status_code == 201, resp.text
    assigned = admin.get(f"/api/branches/users/{resp.json()['id']}").json()
    assert assigned["default_branch_id"] == str(ho.id)
    assert assigned["branch_ids"] == [str(ho.id)]


def test_auth_me_exposes_branch_access(client: TestClient, db_session: Session) -> None:
    ho = _head_office(db_session)
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    make_user(db_session, username="viewer1", role=UserRole.VIEWER)
    admin = _client("admin1")
    b1 = _create_branch(admin, "B1")

    me = admin.get("/api/auth/me").json()
    assert me["can_view_all_branches"] is True
    assert me["default_branch_id"] == str(ho.id)
    assert {b["code"] for b in me["branches"]} == {"HO", "B1"}
    assert set(me["branches"][0]) == {"id", "code", "name", "is_head_office"}
    assert "branches:manage" in me["permissions"]
    assert me["user"]["username"] == "admin1"

    viewer = _client("viewer1")
    vme = viewer.get("/api/auth/me").json()
    assert vme["can_view_all_branches"] is False
    assert [b["code"] for b in vme["branches"]] == ["HO"]
    assert "branches:read" in vme["permissions"]
    assert "branches:manage" not in vme["permissions"]
    # Viewer only sees their own branch in the list; other branch ids are 404.
    assert [b["code"] for b in viewer.get("/api/branches").json()] == ["HO"]
    assert viewer.get(f"/api/branches/{b1['id']}").status_code == 404


# --------------------------------------------------------------------------- CRUD


def test_branch_crud_permissions_and_validation(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    make_user(db_session, username="manager1", role=UserRole.INVENTORY_MANAGER)
    admin = _client("admin1")

    created = _create_branch(
        admin,
        "  dh-01 ",
        name_bn="ঢাকা শাখা",
        address="Dhanmondi",
        phone="+8801700000000",
        invoice_prefix=" dh-inv ",
        vat_bin="123456789",
        price_lock=True,
    )
    assert created["code"] == "DH-01"
    assert created["invoice_prefix"] == "DH-INV"
    assert created["price_lock"] is True and created["is_head_office"] is False

    assert admin.post("/api/branches", json={"code": "dh-01", "name": "Dup"}).status_code == 409
    assert (
        admin.post(
            "/api/branches", json={"code": "X2", "name": "Dup prefix", "invoice_prefix": "dh-inv"}
        ).status_code
        == 409
    )
    assert admin.post("/api/branches", json={"code": "bad code", "name": "X"}).status_code == 422
    assert (
        admin.post("/api/branches", json={"code": "X3", "name": "X", "company_id": "1"})
    ).status_code == 422

    patched = admin.patch(
        f"/api/branches/{created['id']}", json={"name": "Dhaka 1", "address": None}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "Dhaka 1" and patched.json()["address"] is None
    assert patched.json()["phone"] == "+8801700000000"
    assert admin.get(f"/api/branches/{created['id']}").json()["name"] == "Dhaka 1"

    # Non-admin cannot manage branches.
    manager = _client("manager1")
    assert manager.post("/api/branches", json={"code": "M1", "name": "M"}).status_code == 403
    assert (
        manager.patch(f"/api/branches/{created['id']}", json={"name": "Hack"}).status_code == 403
    )
    assert manager.get("/api/branches").status_code == 200

    actions = set(db_session.scalars(select(AuditLog.action)).all())
    assert {"branch.create", "branch.update"} <= actions


def test_head_office_rules(client: TestClient, db_session: Session) -> None:
    ho = _head_office(db_session)
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")

    assert admin.patch(f"/api/branches/{ho.id}", json={"is_active": False}).status_code == 409
    assert admin.patch(f"/api/branches/{ho.id}", json={"is_head_office": False}).status_code == 409

    b1 = _create_branch(admin, "B1")
    moved = admin.patch(f"/api/branches/{b1['id']}", json={"is_head_office": True})
    assert moved.status_code == 200, moved.text
    assert moved.json()["is_head_office"] is True
    db_session.expire_all()
    heads = db_session.scalars(select(Branch).where(Branch.is_head_office.is_(True))).all()
    assert [b.code for b in heads] == ["B1"]

    # The former head office can now be deactivated (holds no stock).
    assert admin.patch(f"/api/branches/{ho.id}", json={"is_active": False}).status_code == 200
    assert admin.patch(f"/api/branches/{ho.id}", json={"is_active": True}).status_code == 200
    # Restore HO as head office for the rest of the suite.
    assert admin.patch(f"/api/branches/{ho.id}", json={"is_head_office": True}).status_code == 200


def test_cannot_deactivate_branch_holding_stock(client: TestClient, db_session: Session) -> None:
    admin_user = make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b1 = _create_branch(admin, "B1")
    loc = admin.post(
        "/api/locations",
        json={"code": "B1-WH", "name": "B1 Warehouse", "branch_id": b1["id"]},
    )
    assert loc.status_code == 201, loc.text
    item_resp = admin.post(
        "/api/items",
        json={"sku": "PAN-01", "name": "Frying pan", "item_type": "component"},
    )
    assert item_resp.status_code == 201, item_resp.text
    item = db_session.get(InventoryItem, uuid.UUID(item_resp.json()["id"]))
    assert item is not None
    apply_stock_movement(
        db_session,
        item=item,
        location_id=uuid.UUID(loc.json()["id"]),
        quantity_delta=Decimal("5"),
        movement_type=MovementType.OPENING_BALANCE,
        performed_by=admin_user.id,
        unit_cost=Decimal("100"),
    )
    db_session.commit()

    resp = admin.patch(f"/api/branches/{b1['id']}", json={"is_active": False})
    assert resp.status_code == 409
    assert "stock" in resp.json()["detail"]


# --------------------------------------------------------------------------- user assignments


def test_assign_user_branches(client: TestClient, db_session: Session) -> None:
    ho = _head_office(db_session)
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    clerk = make_user(db_session, username="clerk1", role=UserRole.OPERATOR)
    admin = _client("admin1")
    b1 = _create_branch(admin, "B1")
    b2 = _create_branch(admin, "B2")
    url = f"/api/branches/users/{clerk.id}"

    ok = admin.put(url, json={"branch_ids": [b1["id"], b2["id"]], "default_branch_id": b2["id"]})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert set(body["branch_ids"]) == {b1["id"], b2["id"]}
    assert body["default_branch_id"] == b2["id"]
    assert admin.get(url).json()["default_branch_id"] == b2["id"]

    # Default must be in the list; at least one branch; unknown ids 404; unknown user 404.
    assert (
        admin.put(url, json={"branch_ids": [b1["id"]], "default_branch_id": b2["id"]}).status_code
        == 422
    )
    assert admin.put(url, json={"branch_ids": [], "default_branch_id": b1["id"]}).status_code == 422
    missing = str(uuid.uuid4())
    assert (
        admin.put(url, json={"branch_ids": [missing], "default_branch_id": missing}).status_code
        == 404
    )
    assert (
        admin.put(
            f"/api/branches/users/{uuid.uuid4()}",
            json={"branch_ids": [str(ho.id)], "default_branch_id": str(ho.id)},
        ).status_code
        == 404
    )

    clerk_client = _client("clerk1")
    me = clerk_client.get("/api/auth/me").json()
    assert me["default_branch_id"] == b2["id"]
    assert {b["code"] for b in me["branches"]} == {"B1", "B2"}
    assert (
        clerk_client.put(
            url, json={"branch_ids": [str(ho.id)], "default_branch_id": str(ho.id)}
        ).status_code
        == 403
    )

    audit = db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "branch.assign_users", AuditLog.entity_id == str(clerk.id)
        )
    )
    assert audit is not None
    assert set(audit.details["branch_codes"]) == {"B1", "B2"}


# --------------------------------------------------------------------------- X-Branch-Id scope


def test_branch_header_scope_and_location_filtering(
    client: TestClient, db_session: Session
) -> None:
    ho = _head_office(db_session)
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    clerk = make_user(db_session, username="clerk1", role=UserRole.INVENTORY_MANAGER)
    admin = _client("admin1")
    b1 = _create_branch(admin, "B1")
    b2 = _create_branch(admin, "B2")
    admin.put(
        f"/api/branches/users/{clerk.id}",
        json={"branch_ids": [b1["id"]], "default_branch_id": b1["id"]},
    )

    # Admin creates a top-level B2 warehouse by switching the active branch.
    b2_wh = admin.post(
        "/api/locations",
        json={"code": "B2-WH", "name": "B2 Warehouse"},
        headers={"X-Branch-Id": b2["id"]},
    )
    assert b2_wh.status_code == 201, b2_wh.text
    assert b2_wh.json()["branch_id"] == b2["id"]
    # Child inherits the parent's branch; a different branch is rejected.
    shelf = admin.post(
        "/api/locations",
        json={"code": "B2-S1", "name": "Shelf", "location_type": "shelf",
              "parent_id": b2_wh.json()["id"]},
        headers={"X-Branch-Id": b2["id"]},
    )
    assert shelf.status_code == 201 and shelf.json()["branch_id"] == b2["id"]
    bad_child = admin.post(
        "/api/locations",
        json={"code": "B2-S2", "name": "Shelf 2", "location_type": "shelf",
              "parent_id": b2_wh.json()["id"], "branch_id": b1["id"]},
        headers={"X-Branch-Id": b2["id"]},
    )
    assert bad_child.status_code == 422
    # Writing with "all" needs one branch.
    assert (
        admin.post(
            "/api/locations", json={"code": "ALL-WH", "name": "X"}, headers={"X-Branch-Id": "all"}
        ).status_code
        == 422
    )

    # Clerk (B1 only): default scope is B1 -> sees nothing from HO/B2.
    clerk_client = _client("clerk1")
    b1_wh = clerk_client.post("/api/locations", json={"code": "B1-WH", "name": "B1 Warehouse"})
    assert b1_wh.status_code == 201 and b1_wh.json()["branch_id"] == b1["id"]
    codes = {loc["code"] for loc in clerk_client.get("/api/locations").json()}
    assert codes == {"B1-WH"}
    assert (
        clerk_client.get("/api/locations", headers={"X-Branch-Id": b1["id"]}).status_code == 200
    )
    # Unassigned branch -> 403; "all" without branches:all -> 403; malformed -> 422.
    assert (
        clerk_client.get("/api/locations", headers={"X-Branch-Id": b2["id"]}).status_code == 403
    )
    assert clerk_client.get("/api/locations", headers={"X-Branch-Id": "all"}).status_code == 403
    assert (
        clerk_client.get("/api/locations", headers={"X-Branch-Id": "not-a-uuid"}).status_code
        == 422
    )
    # Out-of-scope location ids are 404 for updates; out-of-scope parent is 404.
    assert (
        clerk_client.patch(f"/api/locations/{b2_wh.json()['id']}", json={"name": "x"}).status_code
        == 404
    )
    assert (
        clerk_client.post(
            "/api/locations",
            json={"code": "B1-S9", "name": "x", "parent_id": b2_wh.json()["id"]},
        ).status_code
        == 404
    )

    # Admin: default HO scope, explicit B2, and "all".
    assert {loc["code"] for loc in admin.get("/api/locations").json()} == {"MAIN"}
    assert {
        loc["code"] for loc in admin.get("/api/locations", headers={"X-Branch-Id": b2["id"]}).json()
    } == {"B2-WH", "B2-S1"}
    all_codes = {
        loc["code"] for loc in admin.get("/api/locations", headers={"X-Branch-Id": "all"}).json()
    }
    assert all_codes == {"MAIN", "B1-WH", "B2-WH", "B2-S1"}
    assert str(ho.id) in {
        loc["branch_id"] for loc in admin.get("/api/locations").json()
    }


def test_user_without_active_branch_is_forbidden(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    clerk = make_user(db_session, username="clerk1", role=UserRole.OPERATOR)
    admin = _client("admin1")
    b1 = _create_branch(admin, "B1")
    admin.put(
        f"/api/branches/users/{clerk.id}",
        json={"branch_ids": [b1["id"]], "default_branch_id": b1["id"]},
    )
    assert admin.patch(f"/api/branches/{b1['id']}", json={"is_active": False}).status_code == 200

    clerk_client = _client("clerk1")
    resp = clerk_client.get("/api/locations")
    assert resp.status_code == 403
    assert "branch" in resp.json()["detail"]
    # /auth/me still works so the UI can explain the situation.
    me = clerk_client.get("/api/auth/me").json()
    assert me["branches"] == [] and me["default_branch_id"] is None


def test_child_location_rejected_under_inactive_branch_parent(
    client: TestClient, db_session: Session
) -> None:
    """Review fix: no new child locations under a parent in a deactivated branch."""
    make_user(db_session, username="admin_inactive", role=UserRole.ADMIN)
    admin = _client("admin_inactive")
    b3 = _create_branch(admin, "B3")
    wh = admin.post(
        "/api/locations",
        json={"code": "B3-WH", "name": "B3 Warehouse"},
        headers={"X-Branch-Id": b3["id"]},
    )
    assert wh.status_code == 201, wh.text
    assert admin.patch(f"/api/branches/{b3['id']}", json={"is_active": False}).status_code == 200

    child = admin.post(
        "/api/locations",
        json={"code": "B3-S1", "name": "Shelf", "location_type": "shelf",
              "parent_id": wh.json()["id"]},
        headers={"X-Branch-Id": "all"},
    )
    assert child.status_code == 422, child.text


def test_user_branch_assignment_requires_users_manage(
    client: TestClient, db_session: Session
) -> None:
    """Review hardening: assigning branches needs users:manage in addition to branches:manage."""
    admin_user = make_user(db_session, username="admin_assign", role=UserRole.ADMIN)
    target = make_user(db_session, username="target_user", role=UserRole.OPERATOR)
    admin = _client("admin_assign")
    ho_id = str(_head_office(db_session).id)
    body = {"branch_ids": [ho_id], "default_branch_id": ho_id}
    assert admin.put(f"/api/branches/users/{target.id}", json=body).status_code == 200

    # A custom role with branch rights but without users:manage.
    from app.models.role import Role, RolePermission

    limited = Role(code="branch_admin", name="Branch admin", data_scope="all")
    limited.permissions = [
        RolePermission(permission=c)
        for c in sorted(admin_user.role.permission_codes - {"users:manage"})
    ]
    db_session.add(limited)
    db_session.flush()
    admin_user.role_id = limited.id
    db_session.commit()
    assert admin.put(f"/api/branches/users/{target.id}", json=body).status_code == 403
    assert admin.get(f"/api/branches/users/{target.id}").status_code == 403
