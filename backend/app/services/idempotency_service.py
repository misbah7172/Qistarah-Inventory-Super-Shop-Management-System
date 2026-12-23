"""PostgreSQL advisory-locked idempotency guard for critical mutations."""

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.models.manufacturing import IdempotencyKey


def hash_request_payload(payload: dict[str, Any]) -> str:
    """Compute stable SHA-256 hash of a JSON-serializable payload."""
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def acquire_idempotency_guard(
    db: Session, *, scope: str, key: str | None, request_hash: str
) -> dict[str, Any] | None:
    """Serialize duplicate keys and return cached response dict if already completed."""
    if not key:
        return None

    clean_key = key.strip()
    if not clean_key:
        return None

    # Acquire transaction-scoped advisory lock to serialize concurrent retries of same key.
    lock_token = f"{scope}:{clean_key}"
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:lock_token))"),
        {"lock_token": lock_token},
    )

    existing = db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.scope == scope,
            IdempotencyKey.key == clean_key,
        )
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise ConflictError(
                "Idempotency-Key was already used with a different request payload"
            )
        return existing.response_body
    return None


def store_idempotency_result(
    db: Session,
    *,
    scope: str,
    key: str | None,
    request_hash: str,
    status_code: int,
    response_body: dict[str, Any],
    actor_id: uuid.UUID,
) -> None:
    """Persist completed response within the same transaction."""
    if not key or not key.strip():
        return
    db.add(
        IdempotencyKey(
            scope=scope,
            key=key.strip(),
            request_hash=request_hash,
            response_status=status_code,
            response_body=response_body,
            created_by=actor_id,
        )
    )
