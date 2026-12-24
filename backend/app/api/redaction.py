"""Router-level cost redaction (Phase 1 part 3b, ``costs:read``).

``cost_redacting_route(fields)`` returns an ``APIRoute`` class for ``APIRouter(route_class=...)``.
After an endpoint has produced its JSON response, the route nulls every key in ``fields``
(anywhere in the payload) unless the authenticated user holds ``costs:read``. The flag is set by
``deps.get_auth_context`` on ``request.state``; when it is missing (no authenticated user) the
route fails closed and redacts. Non-JSON responses (CSV, files, 204) are left untouched; CSV
exports redact their rows explicitly with ``cost_redaction.redact_costs``.
"""

import json
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

from app.services.cost_redaction import INVENTORY_COST_FIELDS, redact_value

COST_VISIBLE_STATE = "can_see_costs"


def request_can_see_costs(request: Request) -> bool:
    return bool(getattr(request.state, COST_VISIBLE_STATE, False))


def _is_json(response: Response) -> bool:
    media_type = response.media_type or response.headers.get("content-type", "")
    return media_type.split(";")[0].strip() == "application/json"


def cost_redacting_route(fields: frozenset[str] = INVENTORY_COST_FIELDS) -> type[APIRoute]:
    """Build an APIRoute subclass that redacts ``fields`` for users without costs:read."""

    class CostRedactingRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            async def redacting_handler(request: Request) -> Response:
                response = await handler(request)
                if request_can_see_costs(request) or not _is_json(response):
                    return response
                body = bytes(response.body)
                if not body:
                    return response
                data = redact_value(json.loads(body), fields)
                new_body = json.dumps(
                    data, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")
                ).encode("utf-8")
                response.body = new_body
                response.headers["content-length"] = str(len(new_body))
                return response

            return redacting_handler

    return CostRedactingRoute
