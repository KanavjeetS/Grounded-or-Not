"""Bound HTTP request bodies before strict JSON parsing or Pydantic validation."""

from collections.abc import Awaitable, Callable
import os
from typing import Any

from starlette.responses import JSONResponse


DEFAULT_MAX_REQUEST_BYTES = 16 * 1024 * 1024


def configured_max_request_bytes() -> int:
    """Read a positive request-size ceiling from the environment."""
    raw = os.environ.get("GROUNDED_MAX_REQUEST_BYTES")
    if raw is None:
        return DEFAULT_MAX_REQUEST_BYTES
    try:
        maximum = int(raw)
    except ValueError as error:
        raise RuntimeError("GROUNDED_MAX_REQUEST_BYTES must be a positive integer.") from error
    if maximum <= 0:
        raise RuntimeError("GROUNDED_MAX_REQUEST_BYTES must be a positive integer.")
    return maximum


class _RequestBodyTooLarge(Exception):
    pass


class RequestBodyLimitMiddleware:
    """Reject declared or streamed request bodies above the configured ceiling."""

    def __init__(self, app: Callable[..., Awaitable[None]], max_body_bytes: int) -> None:
        if type(max_body_bytes) is not int or max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be a positive integer.")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Awaitable[dict[str, Any]]],
                       send: Callable[..., Awaitable[None]]) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers", [])
        content_lengths = [value for name, value in headers if name.lower() == b"content-length"]
        has_transfer_encoding = any(name.lower() == b"transfer-encoding" for name, _ in headers)
        if len(content_lengths) > 1 or content_lengths and has_transfer_encoding:
            await JSONResponse(status_code=400, content={"detail": "Invalid HTTP request framing."})(
                scope, receive, send,
            )
            return
        if content_lengths:
            declared = content_lengths[0]
            if not declared.isdigit():
                await JSONResponse(status_code=400, content={"detail": "Invalid HTTP request framing."})(
                    scope, receive, send,
                )
                return
            declared_size = int(declared)
            if declared_size > self.max_body_bytes:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": f"Request body exceeds the configured {self.max_body_bytes}-byte limit."},
                )
                await response(scope, receive, send)
                return

        observed_size = 0

        async def limited_receive() -> dict[str, Any]:
            nonlocal observed_size
            message = await receive()
            if message["type"] == "http.request":
                observed_size += len(message.get("body", b""))
                if observed_size > self.max_body_bytes:
                    raise _RequestBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _RequestBodyTooLarge:
            response = JSONResponse(
                status_code=413,
                content={"detail": f"Request body exceeds the configured {self.max_body_bytes}-byte limit."},
            )
            await response(scope, receive, send)
