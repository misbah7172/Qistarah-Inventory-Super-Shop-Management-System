"""Refuse oversized request bodies early.

FastAPI reads and parses the whole body before it runs the sign-in dependency, so without this
anybody could make the server receive any amount of data.
"""

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings

MIB = 1024 * 1024
# Opening-import CSV: 5 million characters, up to three bytes each in Bangla.
LARGEST_JSON_MB = 15
# Multipart headers and JSON escaping. Keep deploy/Caddyfile (request_body max_size) in step.
MARGIN_MB = 5
TOO_LARGE = "The request is too large"


def max_body_bytes() -> int:
    return (max(get_settings().attachment_max_upload_mb, LARGEST_JSON_MB) + MARGIN_MB) * MIB


class BodyLimitMiddleware:
    """413 from the ``Content-Length`` header, or while reading when the length is not given."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = max_body_bytes()
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdecimal() and int(declared[:20]) > limit:
            response = JSONResponse(
                {"detail": TOO_LARGE},
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                headers={"Connection": "close"},
            )
            await response(scope, receive, send)
            return

        received = 0

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, TOO_LARGE)
            return message

        await self.app(scope, counted_receive, send)
