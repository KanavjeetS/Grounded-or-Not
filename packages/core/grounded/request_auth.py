"""Optional bearer-key authentication for single-tenant API deployments."""

from __future__ import annotations

import hmac
import os
import re
from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_API_KEY_PATTERN = re.compile(r"[A-Za-z0-9._~+-]{32,512}\Z")
_PUBLIC_PATHS = frozenset({"/health/live", "/health/ready"})


class APIKeyAuthMiddleware:
    """Require a configured bearer key for API routes while leaving health probes public."""

    def __init__(self, app: ASGIApp, api_key: str | None = None, *, use_environment: bool = True) -> None:
        self.app = app
        configured_key = api_key
        if configured_key is None and use_environment:
            environment_key = os.environ.get("GROUNDED_API_KEY") or None
            key_file = os.environ.get("GROUNDED_API_KEY_FILE") or None
            if environment_key and key_file:
                raise ValueError("Set only one of GROUNDED_API_KEY or GROUNDED_API_KEY_FILE.")
            if key_file:
                try:
                    with Path(key_file).open("rb") as secret_file:
                        secret = secret_file.read(515)
                except OSError as error:
                    raise ValueError("Unable to read GROUNDED_API_KEY_FILE.") from error
                if len(secret) > 514:
                    raise ValueError("GROUNDED_API_KEY_FILE must contain at most 512 key characters and one line ending.")
                if secret.endswith(b"\r\n"):
                    secret = secret[:-2]
                elif secret.endswith((b"\r", b"\n")):
                    secret = secret[:-1]
                try:
                    configured_key = secret.decode("ascii")
                except UnicodeDecodeError as error:
                    raise ValueError("GROUNDED_API_KEY_FILE must contain an ASCII URL-safe key.") from error
            else:
                configured_key = environment_key
        if configured_key is not None and not _API_KEY_PATTERN.fullmatch(configured_key):
            raise ValueError("GROUNDED_API_KEY or GROUNDED_API_KEY_FILE must contain a 32–512 character URL-safe key.")
        self.api_key = configured_key.encode("ascii") if configured_key is not None else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.api_key is None or scope.get("path") in _PUBLIC_PATHS or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        authorization = Headers(scope=scope).get("authorization", "")
        scheme, separator, credential = authorization.partition(" ")
        try:
            supplied_key = credential.encode("ascii") if separator and scheme.lower() == "bearer" else b""
        except UnicodeEncodeError:
            supplied_key = b""
        if hmac.compare_digest(supplied_key, self.api_key):
            await self.app(scope, receive, send)
            return

        response = JSONResponse(
            {"detail": "Not authenticated"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)
