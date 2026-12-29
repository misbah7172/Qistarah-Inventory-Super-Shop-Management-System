"""Shared upload reading with the configured size limit.

By the time an endpoint runs, the whole request body has been received (FastAPI parses it before
the sign-in and permission checks). The request size itself is limited earlier, by
``core/body_limit.py`` and by ``request_body`` in ``deploy/Caddyfile``; the check here is the exact
limit for one file.
"""

from fastapi import UploadFile

from app.core.config import get_settings
from app.core.exceptions import ValidationDomainError


def read_upload(file: UploadFile) -> bytes:
    """File content; 422 when it is larger than ``ATTACHMENT_MAX_UPLOAD_MB``."""
    limit_mb = get_settings().attachment_max_upload_mb
    limit = limit_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise ValidationDomainError(f"File is larger than {limit_mb} MB")
    return data
