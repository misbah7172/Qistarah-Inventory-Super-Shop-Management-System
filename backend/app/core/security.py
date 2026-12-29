"""Password hashing, opaque session token hashing, and cookie helpers."""

import hashlib
import hmac
import secrets

from fastapi import Response
from pwdlib import PasswordHash

from app.core.config import get_settings

SESSION_COOKIE_NAME = "qistarah_session"
CSRF_COOKIE_NAME = "qistarah_csrf"

_password_hasher = PasswordHash.recommended()


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    try:
        return _password_hasher.verify(plain_password, password_hash)
    except Exception:
        return False


# Hash of a random password nobody knows, verified for unknown users (see below).
_DUMMY_PASSWORD_HASH = _password_hasher.hash(secrets.token_urlsafe(32))


def verify_dummy_password(plain_password: str) -> None:
    """Spend the same time as ``verify_password`` so login timing does not reveal whether a
    username exists."""
    verify_password(plain_password, _DUMMY_PASSWORD_HASH)


def generate_token(nbytes: int = 32) -> str:
    """Generate a cryptographically secure URL-safe random token."""
    return secrets.token_urlsafe(nbytes)


def hash_session_token(raw_token: str) -> str:
    """Compute keyed SHA-256 hex digest of an opaque session token."""
    settings = get_settings()
    return hmac.new(
        settings.secret_key.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def hash_login_identifier(value: str) -> str:
    """Keyed hash of a rate-limit key (typed login name or user id)."""
    settings = get_settings()
    return hmac.new(
        settings.secret_key.encode("utf-8"),
        f"login-attempt:{value}".encode(),
        hashlib.sha256,
    ).hexdigest()


def set_auth_cookies(
    response: Response,
    *,
    session_token: str,
    csrf_token: str,
    max_age_seconds: int,
) -> None:
    """Attach HttpOnly session cookie and readable double-submit CSRF cookie."""
    settings = get_settings()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age_seconds,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age_seconds,
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    """Remove session and CSRF cookies on logout."""
    settings = get_settings()
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path="/",
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
    )
