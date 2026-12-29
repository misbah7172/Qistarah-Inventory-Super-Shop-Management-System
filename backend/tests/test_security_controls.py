"""Phase 1 part 4: forced password change, idle timeout, single active session, login audit."""

import re
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app import cli
from app.core import security
from app.core.config import get_settings
from app.core.exceptions import AppError, ForbiddenError, UnauthorizedError
from app.domain.permissions import SYSTEM_ROLES
from app.main import app
from app.models.auth import LoginAttempt, User, UserSession
from app.models.role import Role
from app.models.settings import AuditLog, SystemSetting
from app.services import auth_service
from app.services.role_service import ensure_system_roles, get_role_by_code
from tests.conftest import TEST_DATABASE_URL, login_client, make_user

PASSWORD = "StrongPass123!"
NEW_PASSWORD = "Fresh-Secret-77"
PREVIOUS_REVISION = "b7e4f2a9c351"
FORCED_CODE = "password_change_required"
# (method, path) a user who must change their password can still use.
FORCED_ALLOWED = {
    ("GET", "/api/auth/me"),
    ("POST", "/api/auth/change-password"),
    ("POST", "/api/auth/logout"),
}
PUBLIC = {("GET", "/api/health"), ("POST", "/api/auth/login")}


@pytest.fixture(autouse=True)
def _default_security_settings(db_session: Session) -> None:
    """conftest keeps the settings row between tests: put the security defaults back."""
    db_session.execute(
        update(SystemSetting).values(idle_timeout_minutes=30, single_active_session=False)
    )
    db_session.commit()


def _client(username: str, password: str = PASSWORD, **kwargs: Any) -> TestClient:
    tc = TestClient(app, **kwargs)
    tc.headers.update(login_client(tc, username, password))
    return tc


def _login(tc: TestClient, identifier: str, password: str = PASSWORD, **kwargs: Any) -> Any:
    return tc.post(
        "/api/auth/login", json={"identifier": identifier, "password": password}, **kwargs
    )


def _change(tc: TestClient, current: str, new: str) -> Any:
    return tc.post(
        "/api/auth/change-password", json={"current_password": current, "new_password": new}
    )


def _force(db: Session, user: User) -> None:
    db.execute(update(User).where(User.id == user.id).values(must_change_password=True))
    db.commit()


def _set_settings(db: Session, **values: Any) -> None:
    db.execute(update(SystemSetting).values(**values))
    db.commit()


def _sessions(db: Session, user: User) -> list[UserSession]:
    return list(
        db.scalars(
            select(UserSession)
            .where(UserSession.user_id == user.id)
            .order_by(UserSession.created_at)
            .execution_options(populate_existing=True)
        ).all()
    )


def _age_sessions(db: Session, user: User, **ago: float) -> datetime:
    """Move the user's last activity back; returns the stored time."""
    seen = datetime.now(UTC) - timedelta(**ago)
    db.execute(update(UserSession).where(UserSession.user_id == user.id).values(last_seen_at=seen))
    db.commit()
    return seen


def _audit(db: Session, action: str) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.created_at)
        ).all()
    )


def _all_routes() -> list[tuple[str, str]]:
    return [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    ]


# --------------------------------------------------------------------- forced password change


def test_forced_user_is_blocked_with_a_code(client: TestClient, db_session: Session) -> None:
    _ = client
    user = make_user(db_session, username="forced", role="super_admin")
    _force(db_session, user)
    tc = TestClient(app)
    resp = _login(tc, "forced")
    assert resp.status_code == 200
    assert resp.json()["must_change_password"] is True
    assert resp.json()["idle_timeout_minutes"] == 30
    tc.headers["X-CSRF-Token"] = tc.cookies["qistarah_csrf"]

    for path in ("/api/items", "/api/users", "/api/settings", "/api/sales/invoices"):
        blocked = tc.get(path)
        assert blocked.status_code == 403, path
        assert blocked.json() == {
            "detail": "You must change your password first",
            "code": FORCED_CODE,
        }
    created = tc.post("/api/categories", json={"name": "Pans"})
    assert (created.status_code, created.json()["code"]) == (403, FORCED_CODE)

    me = tc.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["must_change_password"] is True
    assert tc.post("/api/auth/logout").status_code == 204


def test_every_route_but_three_is_closed_to_a_forced_user(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    forced = _client(make_user(db_session, username="forced", role="super_admin").username)
    _force(db_session, db_session.scalars(select(User)).one())
    anonymous = TestClient(app)

    routes = _all_routes()
    assert len(routes) > 150
    assert FORCED_ALLOWED | PUBLIC <= set(routes)
    for method, path in routes:
        if (method, path) in PUBLIC:
            continue
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        assert anonymous.request(method, url).status_code == 401, (method, path)
        if (method, path) in FORCED_ALLOWED:
            continue
        resp = forced.request(method, url)
        assert resp.status_code == 403, (method, path, resp.text)
        assert resp.json().get("code") == FORCED_CODE, (method, path, resp.text)


def test_ordinary_errors_keep_their_body(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="viewer1", role="viewer")
    assert client.get("/api/auth/me").json() == {"detail": "Authentication required"}
    login_client(client, "viewer1")
    assert client.get("/api/users").json() == {"detail": "Permission 'users:manage' required"}


def test_change_password_rotates_session_and_signs_out_others(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    user = make_user(db_session, username="chg", role="viewer")
    _force(db_session, user)
    other = _client("chg")
    tc = _client("chg")
    old_session, old_csrf = tc.cookies["qistarah_session"], tc.cookies["qistarah_csrf"]

    # CSRF is required.
    no_csrf = tc.post(
        "/api/auth/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers={"X-CSRF-Token": ""},
    )
    assert no_csrf.status_code == 403 and "code" not in no_csrf.json()

    resp = _change(tc, PASSWORD, NEW_PASSWORD)
    assert resp.status_code == 200, resp.text
    assert resp.json()["must_change_password"] is False
    assert tc.cookies["qistarah_session"] != old_session
    assert tc.cookies["qistarah_csrf"] != old_csrf

    # The new cookie and CSRF token work; the old CSRF token, cookie and other device do not.
    assert tc.get("/api/items").status_code == 200
    assert tc.post("/api/auth/logout", headers={"X-CSRF-Token": old_csrf}).status_code == 403
    stale = TestClient(app, cookies={"qistarah_session": old_session, "qistarah_csrf": old_csrf})
    assert stale.get("/api/auth/me").status_code == 401
    assert other.get("/api/auth/me").status_code == 401

    db_session.refresh(user)
    assert user.must_change_password is False
    assert user.password_changed_at is not None
    assert _login(TestClient(app), "chg", PASSWORD).status_code == 401
    assert _login(TestClient(app), "chg", NEW_PASSWORD).status_code == 200

    (entry,) = _audit(db_session, "user.password_change")
    assert entry.actor_id == user.id and entry.entity_id == str(user.id)
    assert entry.details["forced"] is True
    assert entry.details["other_sessions_signed_out"] == 1
    everything = str([a.details for a in db_session.scalars(select(AuditLog)).all()])
    assert PASSWORD not in everything and NEW_PASSWORD not in everything


def test_change_password_rejects_bad_input(client: TestClient, db_session: Session) -> None:
    _ = client
    make_user(db_session, username="longname", role="viewer")
    tc = _client("longname")

    wrong = _change(tc, "not-my-password", NEW_PASSWORD)
    assert (wrong.status_code, wrong.json()["detail"]) == (422, "Current password is incorrect")
    for bad in (PASSWORD, "short", "x" * 129, "LongName", "longname@qistarah.test"):
        assert _change(tc, PASSWORD, bad).status_code == 422, bad
    # Still signed in with the old password, and nothing changed.
    assert tc.get("/api/auth/me").status_code == 200
    assert _login(TestClient(app), "longname").status_code == 200
    assert _audit(db_session, "user.password_change") == []


def test_change_password_guesses_are_rate_limited(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    user = make_user(db_session, username="hijacked", role="viewer")
    tc = _client("hijacked")
    for n in range(auth_service.MAX_FAILED_PASSWORD_CHANGES):
        assert _change(tc, f"guess-number-{n}", NEW_PASSWORD).status_code == 422
    # Even the right password is refused now.
    assert _change(tc, PASSWORD, NEW_PASSWORD).status_code == 429
    assert len(_audit(db_session, "user.password_change_failed")) == 10
    db_session.refresh(user)
    assert user.password_changed_at is None


def test_admin_created_and_reset_users_must_change_password(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    admin_user = make_user(db_session, username="boss", role="super_admin")
    admin = _client("boss")
    created = admin.post(
        "/api/users",
        json={
            "username": "newbie",
            "email": "newbie@qistarah.test",
            "full_name": "New Person",
            "password": PASSWORD,
            "role_id": str(get_role_by_code(db_session, "viewer").id),
        },
    )
    assert created.status_code == 201, created.text
    newbie = _client("newbie")
    assert newbie.get("/api/items").json()["code"] == FORCED_CODE
    assert _change(newbie, PASSWORD, NEW_PASSWORD).status_code == 200
    assert newbie.get("/api/items").status_code == 200

    # Resetting someone else's password forces a change again and ends their sessions.
    user_url = f"/api/users/{created.json()['id']}"
    assert admin.patch(user_url, json={"password": "Temporary-99"}).status_code == 200
    ended = newbie.get("/api/auth/me")
    assert ended.status_code == 401 and "code" not in ended.json()
    assert _client("newbie", "Temporary-99").get("/api/auth/me").json()["must_change_password"]

    # One's own password cannot skip the current-password check.
    own = admin.patch(f"/api/users/{admin_user.id}", json={"password": NEW_PASSWORD})
    assert own.status_code == 422 and "Change password" in own.json()["detail"]
    assert _login(TestClient(app), "boss").status_code == 200


def test_bootstrap_and_cli_admins_must_change_password(
    db_session: Session, test_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "bootstrap_admin_username", "envadmin")
    monkeypatch.setattr(settings, "bootstrap_admin_email", "envadmin@qistarah.test")
    monkeypatch.setattr(settings, "bootstrap_admin_password", PASSWORD)
    auth_service.bootstrap_admin_if_configured(db_session)

    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(bind=test_engine, autoflush=False))
    for name, extra in (("cli1", []), ("cli2", ["--no-force-password-change"])):
        argv = ["cli", "create-admin", "--username", name, "--email", f"{name}@qistarah.test"]
        monkeypatch.setattr(
            "sys.argv", [*argv, "--full-name", "Cli Admin", "--password", PASSWORD, *extra]
        )
        cli.main()
    flags = dict(db_session.execute(select(User.username, User.must_change_password)).all())
    assert flags == {"envadmin": True, "cli1": True, "cli2": False}


# --------------------------------------------------------------------------- idle timeout


def test_idle_session_is_rejected_and_revoked(client: TestClient, db_session: Session) -> None:
    user = make_user(db_session, username="sleepy", role="viewer")
    login_client(client, "sleepy")
    _age_sessions(db_session, user, minutes=29)
    assert client.get("/api/auth/me").status_code == 200
    _age_sessions(db_session, user, minutes=31)
    for _attempt in range(2):  # the reason stays available for parallel requests
        resp = client.get("/api/auth/me")
        assert (resp.status_code, resp.json()["code"]) == (401, "session_idle")
    (session,) = _sessions(db_session, user)
    assert session.revoked_at is not None and session.revoke_reason == "idle"


def test_idle_setting_applies_to_the_next_request(
    client: TestClient, db_session: Session
) -> None:
    user = make_user(db_session, username="tuned", role="viewer")
    login_client(client, "tuned")
    _set_settings(db_session, idle_timeout_minutes=60)
    _age_sessions(db_session, user, minutes=45)
    assert client.get("/api/auth/me").json()["idle_timeout_minutes"] == 60
    _age_sessions(db_session, user, minutes=6)
    _set_settings(db_session, idle_timeout_minutes=5)
    assert client.get("/api/auth/me").json()["code"] == "session_idle"


def test_activity_slides_at_most_once_per_minute(
    client: TestClient, db_session: Session
) -> None:
    user = make_user(db_session, username="busy", role="viewer")
    headers = login_client(client, "busy")

    recent = _age_sessions(db_session, user, seconds=40)
    assert client.get("/api/items").status_code == 200
    assert _sessions(db_session, user)[0].last_seen_at == recent

    older = _age_sessions(db_session, user, minutes=2)
    # A request without the CSRF token is refused and does not count as activity.
    assert client.post("/api/categories", json={"name": "X"}).status_code == 403
    assert _sessions(db_session, user)[0].last_seen_at == older
    assert client.get("/api/items").status_code == 200
    assert _sessions(db_session, user)[0].last_seen_at > older + timedelta(minutes=1)
    assert client.post("/api/auth/logout", headers=headers).status_code == 204


def test_absolute_expiry_still_applies(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="expired", role="viewer")
    login_client(client, "expired")
    db_session.execute(
        update(UserSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    db_session.commit()
    assert client.get("/api/auth/me").json() == {"detail": "Session expired or invalid"}


def _raw_login(db: Session, username: str) -> tuple[User, str]:
    user, raw_token, _csrf, _ttl = auth_service.authenticate_user(
        db, identifier=username, password=PASSWORD, ip_address="198.51.100.7", user_agent="pytest"
    )
    return user, raw_token


def test_sliding_update_releases_its_lock_and_survives_rollback(
    db_session: Session, test_engine: Engine
) -> None:
    user = make_user(db_session, username="locker", role="viewer")
    _, raw_token = _raw_login(db_session, "locker")
    old = _age_sessions(db_session, user, minutes=5)
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    with make_session() as request_db, make_session() as other_db:
        session, _user = auth_service.resolve_session(request_db, raw_token)
        auth_service.touch_session(request_db, session)
        # The request's transaction is still running; another one can write the row at once.
        other_db.execute(text("SET LOCAL lock_timeout = '500ms'"))
        other_db.execute(update(UserSession).values(user_agent="other"))
        other_db.commit()
        request_db.rollback()
    assert _sessions(db_session, user)[0].last_seen_at > old


def test_sliding_update_cannot_revive_a_revoked_session(
    db_session: Session, test_engine: Engine
) -> None:
    user = make_user(db_session, username="revived", role="viewer")
    _, raw_token = _raw_login(db_session, "revived")
    old = _age_sessions(db_session, user, minutes=5)
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    with make_session() as request_db, make_session() as other_db:
        session, _user = auth_service.resolve_session(request_db, raw_token)
        other_db.execute(
            update(UserSession).values(revoked_at=datetime.now(UTC), revoke_reason="replaced")
        )
        other_db.commit()
        with pytest.raises(UnauthorizedError) as caught:
            auth_service.touch_session(request_db, session)
    assert caught.value.code == "session_replaced"
    (row,) = _sessions(db_session, user)
    assert row.revoked_at is not None and row.last_seen_at == old


# --------------------------------------------------------------------------- single session


def test_global_single_session_displaces_the_other_device(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="solo", role="viewer")
    make_user(db_session, username="bystander", role="viewer")
    bystander = _client("bystander")
    first, second = _client("solo"), _client("solo")
    # Off by default: both devices stay signed in, also right after switching the rule on.
    _set_settings(db_session, single_active_session=True)
    assert first.get("/api/auth/me").status_code == second.get("/api/auth/me").status_code == 200

    third = _client("solo")
    for displaced in (first, second):
        resp = displaced.get("/api/auth/me")
        assert (resp.status_code, resp.json()["code"]) == (401, "session_replaced")
    assert third.get("/api/auth/me").status_code == 200
    assert bystander.get("/api/auth/me").status_code == 200
    logins = [a.details for a in _audit(db_session, "auth.login")]
    assert logins[-1]["other_sessions_signed_out"] == 2
    assert "other_sessions_signed_out" not in logins[0]


def test_role_single_session_flag(client: TestClient, db_session: Session) -> None:
    _ = client
    make_user(db_session, username="boss", role="super_admin")
    make_user(db_session, username="till", role="cashier")
    make_user(db_session, username="watcher", role="viewer")
    watcher = _client("watcher")
    _client("watcher")
    assert watcher.get("/api/auth/me").status_code == 200

    # The cashier role ships with the flag on.
    till = _client("till")
    till2 = _client("till")
    assert till.get("/api/auth/me").json()["code"] == "session_replaced"

    admin = _client("boss")
    roles = {r["code"]: r for r in admin.get("/api/roles").json()}
    assert {c for c, r in roles.items() if r["single_active_session"]} == {"cashier"}
    off = admin.patch(
        f"/api/roles/{roles['cashier']['id']}", json={"single_active_session": False}
    )
    assert off.status_code == 200 and off.json()["single_active_session"] is False
    assert _audit(db_session, "role.update")[-1].details["single_active_session"] == {
        "from": "True",
        "to": "False",
    }
    _client("till")
    assert till2.get("/api/auth/me").status_code == 200

    # A startup sync does not bring the seed value back over the admin's choice.
    ensure_system_roles(db_session)
    cashier = get_role_by_code(db_session, "cashier")
    db_session.refresh(cashier)
    assert cashier.single_active_session is False

    custom = admin.post(
        "/api/roles",
        json={"code": "kiosk", "name": "Kiosk", "permissions": [], "single_active_session": True},
    )
    assert custom.status_code == 201 and custom.json()["single_active_session"] is True


def _in_threads(count: int, work: Callable[[], None]) -> None:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the main thread
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    if errors:
        raise errors[0]


def test_simultaneous_logins_leave_one_session(db_session: Session, test_engine: Engine) -> None:
    user = make_user(db_session, username="racer", role="cashier")
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    for _round in range(3):
        barrier = threading.Barrier(4)

        def login(barrier: threading.Barrier = barrier) -> None:
            with make_session() as db:
                barrier.wait(timeout=30)
                _raw_login(db, "racer")

        _in_threads(4, login)
        assert len([s for s in _sessions(db_session, user) if s.revoked_at is None]) == 1
    db_session.rollback()


def test_login_waits_for_the_user_row_lock(db_session: Session, test_engine: Engine) -> None:
    make_user(db_session, username="waiter", role="cashier")
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    with make_session() as holder, test_engine.connect() as conn:
        holder.execute(select(User.id).with_for_update(key_share=True))
        # On the connection: the login commits its attempt before it takes the row lock, which
        # would end a SET LOCAL.
        conn.execute(text("SET lock_timeout = '300ms'"))
        conn.commit()
        with Session(bind=conn, autoflush=False) as login_db, pytest.raises(OperationalError):
            _raw_login(login_db, "waiter")
        conn.invalidate()  # the timeout must not leak into the pool


# ------------------------------------------------------------------------------ login audit


def test_login_audit_rows(client: TestClient, db_session: Session) -> None:
    user = make_user(db_session, username="audited", role="viewer")
    agent = {"User-Agent": "Till-Browser/1.0"}
    typed = "MySecretPassword99"

    known = _login(client, "audited", "WrongPassword!", headers=agent)
    unknown = _login(client, typed, "whatever-1", headers=agent)
    assert known.status_code == unknown.status_code == 401
    assert known.json() == unknown.json()  # generic either way
    assert _login(client, "audited", headers=agent).status_code == 200
    csrf = {"X-CSRF-Token": client.cookies["qistarah_csrf"], **agent}
    assert client.post("/api/auth/logout", headers=csrf).status_code == 204

    by_reason = {a.details["reason"]: a for a in _audit(db_session, "auth.login_failed")}
    assert by_reason["wrong_password"].entity_id == str(user.id)
    assert by_reason["unknown_user"].entity_id == "unknown"
    for failed in by_reason.values():
        assert failed.actor_id is None
        assert (failed.details["ip"], failed.details["user_agent"]) == (
            "testclient",
            "Till-Browser/1.0",
        )
    for action in ("auth.login", "auth.logout"):
        (entry,) = _audit(db_session, action)
        assert (entry.actor_id, entry.entity_id) == (user.id, str(user.id))
        assert entry.details["user_agent"] == "Till-Browser/1.0"
    rows = db_session.scalars(select(AuditLog)).all()
    stored = str([(a.entity_id, a.details) for a in rows]).lower()
    assert typed.lower() not in stored
    (session,) = _sessions(db_session, user)
    assert session.revoke_reason == "logout"

    db_session.execute(update(User).values(is_active=False))
    db_session.commit()
    assert _login(client, "audited").json() == known.json()
    assert _audit(db_session, "auth.login_failed")[-1].details["reason"] == "inactive"


def _fail_login(tc: TestClient, identifier: str) -> int:
    return int(_login(tc, identifier, "WrongPassword!").status_code)


def _from_ip(ip: str) -> TestClient:
    return TestClient(app, client=(ip, 5000))


def test_lockout_is_per_account_and_address(client: TestClient, db_session: Session) -> None:
    """One person's typing mistakes must not stop the shop."""
    _ = client
    user = make_user(db_session, username="clumsy", role="viewer")
    make_user(db_session, username="colleague", role="viewer")
    shop = _from_ip("198.51.100.1")
    for _ in range(auth_service.MAX_FAILED_PER_ACCOUNT_AND_IP):
        assert _fail_login(shop, "clumsy") == 401
    for _ in range(5):
        assert _login(shop, "clumsy").status_code == 429
        assert _login(shop, "CLUMSY@qistarah.test").status_code == 429  # the same account
    assert _login(shop, "colleague").status_code == 200
    assert _login(_from_ip("198.51.100.2"), "clumsy").status_code == 200

    (blocked,) = _audit(db_session, "auth.login_blocked")
    assert blocked.entity_id == str(user.id) and blocked.actor_id is None
    assert (blocked.details["limit"], blocked.details["ip"]) == ("account_and_ip", "198.51.100.1")


def test_unknown_names_are_limited_like_known_ones(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="known", role="viewer")
    answers = {}
    for name in ("known", "typed-secret-text"):
        answers[name] = [_login(client, name, "WrongPassword!") for _ in range(12)]
    known, unknown = ([(r.status_code, r.json()) for r in a] for a in answers.values())
    assert known == unknown
    assert [status for status, _body in known] == [401] * 10 + [429] * 2

    # The typed text is stored nowhere in clear.
    hashes = db_session.scalars(select(LoginAttempt.identifier_hash)).all()
    assert len(set(hashes)) == 2 and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)
    blocked = _audit(db_session, "auth.login_blocked")
    assert len(blocked) == 2
    assert "typed-secret-text" not in str([(b.entity_id, b.details) for b in blocked])


def test_wide_limits_per_address_and_per_account(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = client
    assert (auth_service.MAX_FAILED_PER_ACCOUNT, auth_service.MAX_FAILED_PER_IP) == (50, 100)
    monkeypatch.setattr(auth_service, "MAX_FAILED_PER_ACCOUNT", 4)
    monkeypatch.setattr(auth_service, "MAX_FAILED_PER_IP", 6)
    user = make_user(db_session, username="target", role="viewer")

    # Many addresses, one account: one audit row, however many addresses follow.
    for n in range(4):
        assert _fail_login(_from_ip(f"198.51.100.{n}"), "target") == 401
    for n in range(4, 8):
        assert _login(_from_ip(f"198.51.100.{n}"), "target").status_code == 429
    # One address, many names: one audit row, however many names follow.
    sprayer = _from_ip("198.51.100.99")
    statuses = [_fail_login(sprayer, f"name-{n}") for n in range(10)]
    assert statuses == [401] * 6 + [429] * 4
    rows = [(b.details["limit"], b.entity_id) for b in _audit(db_session, "auth.login_blocked")]
    assert rows == [("account", str(user.id)), ("ip", "unknown")]


def test_login_names_cannot_lock_a_password_change(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    user = make_user(db_session, username="victim", role="viewer")
    tc = _client("victim")
    for name in (f"change-password:{user.id}", f"user:{user.id}"):
        for _ in range(10):
            assert _fail_login(_from_ip("198.51.100.3"), name) == 401
    assert _change(tc, PASSWORD, NEW_PASSWORD).status_code == 200


def test_password_change_failures_do_not_count_as_logins(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = client
    monkeypatch.setattr(auth_service, "MAX_FAILED_PER_IP", 3)
    make_user(db_session, username="fumbler", role="viewer")
    tc = _client("fumbler")
    for _ in range(10):
        assert _change(tc, "wrong-guess", NEW_PASSWORD).status_code == 422
    assert _change(tc, PASSWORD, NEW_PASSWORD).status_code == 429
    assert _login(TestClient(app), "fumbler").status_code == 200


def test_parallel_guesses_stay_within_the_limit(
    db_session: Session, test_engine: Engine
) -> None:
    user = make_user(db_session, username="hammered", role="viewer")
    _, token = _raw_login(db_session, "hammered")
    session_id = _sessions(db_session, user)[0].id
    assert token
    user_id = user.id
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def results(attempt: Callable[[Session, int], object]) -> list[int]:
        statuses: list[int] = []
        numbers = iter(range(16))
        barrier = threading.Barrier(16)

        def work() -> None:
            n = next(numbers)
            with make_session() as db:
                db.connection()
                db.rollback()
                barrier.wait(timeout=30)
                try:
                    attempt(db, n)
                except AppError as exc:
                    statuses.append(exc.status_code)

        _in_threads(16, work)
        return sorted(statuses)

    def guess_login(db: Session, n: int) -> object:
        # Half with the username, half with the email: still one account.
        name = "hammered" if n % 2 else "hammered@qistarah.test"
        return auth_service.authenticate_user(
            db, identifier=name, password=f"guess-{n}", ip_address="198.51.100.8", user_agent=None
        )

    def guess_change(db: Session, n: int) -> object:
        return auth_service.change_own_password(
            db,
            user_id=user_id,
            session_id=session_id,
            current_password=f"guess-{n}",
            new_password=NEW_PASSWORD,
            ip_address="198.51.100.8",
            user_agent=None,
        )

    assert results(guess_login) == [401] * 10 + [429] * 6
    assert results(guess_change) == [422] * 10 + [429] * 6


def test_password_checks_run_outside_a_transaction(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_user(db_session, username="slowhash", role="viewer")
    open_transactions: list[bool] = []

    def watch(name: str) -> None:
        real = getattr(auth_service, name)

        def wrapper(*args: str) -> object:
            open_transactions.append(db_session.in_transaction())
            return real(*args)

        monkeypatch.setattr(auth_service, name, wrapper)

    for name in ("verify_password", "verify_dummy_password", "hash_password"):
        watch(name)
    _login(client, "nobody")
    client.headers.update(login_client(client, "slowhash"))
    assert _change(client, PASSWORD, NEW_PASSWORD).status_code == 200
    assert open_transactions == [False] * 4


def test_old_attempts_are_purged(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="tidy", role="viewer")
    assert _fail_login(client, "tidy") == 401
    assert _fail_login(client, "tidy") == 401
    first = db_session.scalars(select(LoginAttempt.id)).first()
    db_session.execute(
        update(LoginAttempt)
        .where(LoginAttempt.id == first)
        .values(attempted_at=datetime.now(UTC) - timedelta(hours=25))
    )
    db_session.commit()
    assert _login(client, "tidy").status_code == 200
    left = db_session.scalars(select(LoginAttempt.id)).all()
    assert len(left) == 2 and first not in left


def test_unknown_user_costs_a_password_check(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same work for an unknown, disabled and known user (timing itself would be flaky)."""
    make_user(db_session, username="known", role="viewer")
    make_user(db_session, username="gone", role="viewer")
    db_session.execute(update(User).where(User.username == "gone").values(is_active=False))
    db_session.commit()
    calls: list[str] = []
    real = security.verify_password

    def counting(plain: str, hashed: str) -> bool:
        calls.append(hashed)
        return real(plain, hashed)

    monkeypatch.setattr(security, "verify_password", counting)
    monkeypatch.setattr(auth_service, "verify_password", counting)
    for name in ("known", "gone", "nobody"):
        calls.clear()
        assert _login(client, name, "WrongPassword!").status_code == 401
        assert len(calls) == 1 and calls[0].startswith("$argon2id$"), name


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # A direct public client cannot choose its address.
        ("198.51.100.9", "1.2.3.4", "198.51.100.9"),
        # Behind the proxy: only the value the proxy appended counts.
        ("172.18.0.5", "1.2.3.4, 198.51.100.9", "198.51.100.9"),
        ("127.0.0.1", "198.51.100.9", "198.51.100.9"),
        ("::ffff:10.0.0.2", "2001:db8::1", "2001:db8::1"),
        ("172.18.0.5", "not-an-ip", "172.18.0.5"),
        ("172.18.0.5", None, "172.18.0.5"),
    ],
)
def test_client_ip_ignores_forged_forwarded_for(
    client: TestClient, db_session: Session, peer: str, forwarded: str | None, expected: str
) -> None:
    _ = client
    make_user(db_session, username="remote", role="viewer")
    headers = {} if forwarded is None else {"X-Forwarded-For": forwarded}
    tc = TestClient(app, client=(peer, 5000))
    assert _login(tc, "remote", headers=headers).status_code == 200
    assert _audit(db_session, "auth.login")[0].details["ip"] == expected
    assert db_session.scalars(select(LoginAttempt.ip_address)).all() == [expected]


def test_forged_header_does_not_escape_the_ip_rate_limit(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = client, db_session
    monkeypatch.setattr(auth_service, "MAX_FAILED_PER_IP", 5)
    attacker = _from_ip("172.18.0.5")
    statuses = [
        _login(
            attacker,
            f"user-{n}",
            "WrongPassword!",
            headers={"X-Forwarded-For": f"10.9.8.{n}, 198.51.100.9"},
        ).status_code
        for n in range(6)
    ]
    assert statuses == [401] * 5 + [429]


# ------------------------------------------------------------------------- settings, errors


def test_security_settings_need_users_manage(client: TestClient, db_session: Session) -> None:
    _ = client
    make_user(db_session, username="boss", role="super_admin")
    admin = _client("boss")
    role = admin.post(
        "/api/roles",
        json={
            "code": "settings_only",
            "name": "Settings only",
            "permissions": ["settings:manage", "items:read"],
        },
    )
    assert role.status_code == 201, role.text
    make_user(db_session, username="tweaker", role="settings_only")
    tweaker = _client("tweaker")
    original_name = admin.get("/api/settings").json()["company_name"]
    assert tweaker.patch("/api/settings", json={"company_name": original_name}).status_code == 200
    for payload in ({"idle_timeout_minutes": 1440}, {"single_active_session": True}):
        assert tweaker.patch("/api/settings", json=payload).status_code == 403, payload

    for minutes in (4, 1441):
        bad = admin.patch("/api/settings", json={"idle_timeout_minutes": minutes})
        assert bad.status_code == 422
    saved = admin.patch(
        "/api/settings", json={"idle_timeout_minutes": 15, "single_active_session": True}
    )
    assert saved.status_code == 200
    assert (saved.json()["idle_timeout_minutes"], saved.json()["single_active_session"]) == (
        15,
        True,
    )
    assert _audit(db_session, "settings.update")[-1].details == {
        "idle_timeout_minutes": {"from": 30, "to": 15},
        "single_active_session": {"from": False, "to": True},
    }


def test_idle_timeout_check_constraint(db_session: Session) -> None:
    with pytest.raises(IntegrityError):
        db_session.execute(update(SystemSetting).values(idle_timeout_minutes=4))
    db_session.rollback()


def test_error_code_is_optional() -> None:
    assert AppError("x").code is None
    assert ForbiddenError("x").code is None
    assert UnauthorizedError("x", code="session_idle").code == "session_idle"


# -------------------------------------------------------------------------------- migration


def test_migration_round_trip(
    client: TestClient, db_session: Session, test_engine: Engine
) -> None:
    _ = client
    make_user(db_session, username="old_user", role="viewer")
    _client("old_user")
    db_session.commit()
    db_session.close()

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    columns = text(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND "
        "column_name IN ('must_change_password', 'password_changed_at', 'last_seen_at', "
        "'revoke_reason', 'idle_timeout_minutes', 'single_active_session')"
    )
    try:
        command.downgrade(cfg, PREVIOUS_REVISION)
        with test_engine.connect() as conn:
            assert conn.scalar(columns) == 0
    finally:
        command.upgrade(cfg, "head")

    with test_engine.connect() as conn:
        assert conn.scalar(columns) == 7
    # Existing users are not forced and existing sessions stay alive.
    user = db_session.scalars(select(User)).one()
    db_session.refresh(user)
    assert user.must_change_password is False and user.password_changed_at is None
    (session,) = _sessions(db_session, user)
    assert datetime.now(UTC) - session.last_seen_at < timedelta(minutes=5)
    # The migrated roles match the seed used for new databases.
    flags = dict(
        db_session.execute(select(Role.code, Role.single_active_session)).tuples().all()
    )
    assert flags == {r.code: r.single_active_session for r in SYSTEM_ROLES}
    changes = [a.details["single_active_session"] for a in _audit(db_session, "role.system_update")]
    assert changes == [{"from": True, "to": False}, {"from": False, "to": True}]
    db_session.rollback()


def test_login_attempt_migration_converts_live_rows(
    client: TestClient, db_session: Session, test_engine: Engine
) -> None:
    _ = client
    user = make_user(db_session, username="convert", role="viewer")
    user_id = user.id
    # Later migrations audit the role permissions they take away and give back.
    other_audits = select(AuditLog.id).where(AuditLog.action.not_like(r"role.system\_%"))
    audit_before = len(db_session.scalars(other_audits).all())
    db_session.commit()
    db_session.close()

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    insert = text(
        "INSERT INTO login_attempts (id, identifier, ip_address, succeeded, attempted_at) "
        "VALUES (gen_random_uuid(), :name, '198.51.100.4', :ok, now() - make_interval(mins => :m))"
    )
    try:
        command.downgrade(cfg, "c9f1a4d7e362")
        with test_engine.begin() as conn:
            for name, ok, minutes in (
                ("convert", False, 1),
                ("convert@qistarah.test", False, 2),
                ("some typed text", False, 3),
                ("convert", True, 1),
                ("convert", False, 16),
                (f"change-password:{user_id}", False, 1),
            ):
                conn.execute(insert, {"name": name, "ok": ok, "m": minutes})
    finally:
        command.upgrade(cfg, "head")

    rows = db_session.execute(
        select(LoginAttempt.kind, LoginAttempt.identifier_hash).order_by(
            LoginAttempt.attempted_at.desc()
        )
    ).all()
    account = security.hash_login_identifier(f"user:{user_id}")
    typed = security.hash_login_identifier("name:some typed text")
    assert [tuple(r) for r in rows] == [("login", account), ("login", account), ("login", typed)]
    assert len(db_session.scalars(other_audits).all()) == audit_before
    db_session.rollback()
