"""The picture of a logo. Setting it: ``/settings/logo`` and ``/branches/{id}/logo``."""

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.api.deps import require_permission
from app.models.auth import User
from app.services.logo_service import get_logo_file

router = APIRouter(prefix="/logos", tags=["logos"])


@router.get("/{logo_id}")
def get_logo_endpoint(
    logo_id: uuid.UUID,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
) -> FileResponse:
    """Not branch-scoped: ``<img>`` cannot send ``X-Branch-Id``, and a logo is public anyway."""
    return FileResponse(
        get_logo_file(logo_id),
        media_type="image/webp",
        headers={
            "X-Content-Type-Options": "nosniff",
            # An id never gets another picture.
            "Cache-Control": "private, max-age=604800, immutable",
        },
    )
