"""Tenant-scoped Redis idempotency for policy mutation requests."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_IDEMPOTENT_ROUTES = frozenset({
    ("POST", "/v1/batches"),
    ("POST", "/v1/policy-store/install"), ("POST", "/v1/policy-store/activate"),
    ("POST", "/v1/policy-store/restore"),
})
_BATCH_MUTATION_ROUTE = re.compile(r"(?:POST /v1/batches/[0-9a-f]{32}/cancel|DELETE /v1/batches/[0-9a-f]{32})\Z")
_KEY_PATTERN = re.compile(r"[A-Za-z0-9._~-]{1,128}\Z")
_KEY_PREFIX_PATTERN = re.compile(r"[A-Za-z0-9:_-]{1,128}\Z")
_MAX_CACHED_RESPONSE_BYTES = 1024 * 1024
_PENDING_LEASE_SECONDS = 300
_PENDING_RENEW_INTERVAL_SECONDS = 60
_RENEW_IF_OWNER = """
local current = redis.call('GET', KEYS[1])
if not current then return 0 end
local record = cjson.decode(current)
if record.owner ~= ARGV[1] then return 0 end
return redis.call('EXPIRE', KEYS[1], ARGV[2])
"""
_COMPLETE_IF_OWNER = """
local current = redis.call('GET', KEYS[1])
if not current then return 0 end
local record = cjson.decode(current)
if record.owner ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""
_RELEASE_IF_OWNER = """
local current = redis.call('GET', KEYS[1])
if not current then return 0 end
local record = cjson.decode(current)
if record.owner ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""


async def _batch_request_body(scope: Scope, body: bytes) -> bytes:
    """Hash parsed multipart fields so random boundaries do not affect retries."""
    sent = False

    async def replay_receive() -> Message:
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    form: FormData | None = None
    try:
        form = await Request(scope, replay_receive).form()
        parts: list[dict[str, str | int]] = []
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                content_hash = hashlib.sha256()
                content_size = 0
                while chunk := await value.read(1024 * 1024):
                    content_hash.update(chunk)
                    content_size += len(chunk)
                parts.append({
                    "name": name, "filename": value.filename or "",
                    "size": content_size, "sha256": content_hash.hexdigest(),
                })
            else:
                parts.append({"name": name, "value": str(value)})
        return json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (MultiPartException, ValueError, UnicodeError, OSError):
        # Let FastAPI return its validation error; invalid uploads use exact bytes.
        return body
    finally:
        if form is not None:
            await form.close()


def configured_idempotency() -> tuple[str, int, str] | None:
    """Return optional shared backend settings for idempotent writes."""
    redis_url = os.environ.get("GROUNDED_API_IDEMPOTENCY_REDIS_URL", "").strip()
    raw_ttl = os.environ.get("GROUNDED_API_IDEMPOTENCY_TTL_SECONDS", "").strip()
    if not redis_url:
        if raw_ttl:
            raise RuntimeError("GROUNDED_API_IDEMPOTENCY_TTL_SECONDS requires GROUNDED_API_IDEMPOTENCY_REDIS_URL.")
        return None
    try:
        parsed_url = urlsplit(redis_url)
    except ValueError as error:
        raise RuntimeError("GROUNDED_API_IDEMPOTENCY_REDIS_URL must be a redis:// or rediss:// URL.") from error
    if parsed_url.scheme not in {"redis", "rediss"} or not parsed_url.hostname:
        raise RuntimeError("GROUNDED_API_IDEMPOTENCY_REDIS_URL must be a redis:// or rediss:// URL with a host.")
    try:
        ttl_seconds = int(raw_ttl) if raw_ttl else 86_400
    except ValueError as error:
        raise RuntimeError("GROUNDED_API_IDEMPOTENCY_TTL_SECONDS must be between 60 and 604800.") from error
    if not 60 <= ttl_seconds <= 604_800:
        raise RuntimeError("GROUNDED_API_IDEMPOTENCY_TTL_SECONDS must be between 60 and 604800.")
    prefix = os.environ.get("GROUNDED_API_IDEMPOTENCY_KEY_PREFIX", "grounded:api:idempotency").strip()
    if not _KEY_PREFIX_PATTERN.fullmatch(prefix):
        raise RuntimeError("GROUNDED_API_IDEMPOTENCY_KEY_PREFIX must contain 1–128 safe key characters.")
    return redis_url, ttl_seconds, prefix


class RequestIdempotencyMiddleware:
    """Replay completed durable writes and reject conflicting concurrent retries."""

    def __init__(self, app: ASGIApp, config: tuple[str, int, str] | None) -> None:
        self.app = app
        self.ttl_seconds = config[1] if config else 0
        self.key_prefix = config[2] if config else ""
        self.redis = Redis.from_url(
            config[0], socket_connect_timeout=1, socket_timeout=1, retry_on_timeout=False,
        ) if config else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            try:
                await self.app(scope, receive, send)
            finally:
                if self.redis is not None:
                    await self.redis.aclose()
            return
        route = f"{scope.get('method')} {scope.get('path')}"
        if (scope["type"] != "http" or (scope.get("method"), scope.get("path")) not in _IDEMPOTENT_ROUTES
                and not _BATCH_MUTATION_ROUTE.fullmatch(route)):
            await self.app(scope, receive, send)
            return

        key_headers = [value.decode("latin-1") for name, value in scope.get("headers", [])
                       if name.lower() == b"idempotency-key"]
        if len(key_headers) > 1:
            await JSONResponse({"detail": "Send exactly one Idempotency-Key header."}, status_code=400)(scope, receive, send)
            return
        if not key_headers:
            await self.app(scope, receive, send)
            return
        supplied_key = key_headers[0]
        if not _KEY_PATTERN.fullmatch(supplied_key):
            response = JSONResponse({"detail": "Idempotency-Key must be 1–128 URL-safe characters."}, status_code=400)
            await response(scope, receive, send)
            return
        if self.redis is None:
            response = JSONResponse(
                {"detail": "Idempotent policy writes require the configured shared Redis service."},
                status_code=503, headers={"Retry-After": "1"},
            )
            await response(scope, receive, send)
            return

        body = bytearray()
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body.extend(message.get("body", b""))
            more_body = message.get("more_body", False)
        body_bytes = bytes(body)
        tenant_id = scope.get("state", {}).get("tenant_id", "local")
        if not isinstance(tenant_id, str):
            response = JSONResponse({"detail": "Authenticated tenant identity is unavailable."}, status_code=503)
            await response(scope, receive, send)
            return
        tenant_hash = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
        endpoint_hash = hashlib.sha256(f"{scope['method']}:{scope['path']}".encode("ascii")).hexdigest()[:16]
        normalized_body = body_bytes
        if scope["path"] == "/v1/batches":
            content_types = [value for name, value in scope.get("headers", []) if name.lower() == b"content-type"]
            if len(content_types) == 1:
                if content_types[0].lower().startswith(b"multipart/form-data"):
                    normalized_body = await _batch_request_body(scope, body_bytes)
        request_hash = hashlib.sha256(
            b"\0".join((scope["method"].encode(), scope["path"].encode(), scope.get("query_string", b""), normalized_body))
        ).hexdigest()
        key_hash = hashlib.sha256(supplied_key.encode("ascii")).hexdigest()
        redis_key = f"{self.key_prefix}:{tenant_hash}:{endpoint_hash}:{key_hash}"
        owner = secrets.token_urlsafe(24)
        pending_record = json.dumps({"state": "pending", "owner": owner, "request_hash": request_hash})
        try:
            acquired = await self.redis.set(redis_key, pending_record, ex=_PENDING_LEASE_SECONDS, nx=True)
            if not acquired:
                stored = await self.redis.get(redis_key)
                if stored is None:
                    acquired = await self.redis.set(redis_key, pending_record, ex=_PENDING_LEASE_SECONDS, nx=True)
                else:
                    cached = self._decode_record(stored)
                    if cached.get("request_hash") != request_hash:
                        await JSONResponse(
                            {"detail": "Idempotency-Key was already used with a different request."}, status_code=409,
                        )(scope, receive, send)
                        return
                    if cached.get("state") == "complete":
                        await self._replay(cached, send)
                        return
                    await JSONResponse(
                        {"detail": "A request with this Idempotency-Key is still in progress."},
                        status_code=409, headers={"Retry-After": "1"},
                    )(scope, receive, send)
                    return
            if not acquired:
                await JSONResponse(
                    {"detail": "A request with this Idempotency-Key is still in progress."},
                    status_code=409, headers={"Retry-After": "1"},
                )(scope, receive, send)
                return
        except (RedisError, OSError, TypeError, ValueError, UnicodeError):
            await JSONResponse(
                {"detail": "API idempotency service is temporarily unavailable."},
                status_code=503, headers={"Retry-After": "1"},
            )(scope, receive, send)
            return

        body_sent = False

        async def replay_receive() -> Message:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return await receive()

        response_status = 500
        response_headers: list[tuple[bytes, bytes]] = []
        response_body = bytearray()
        response_too_large = False
        response_sent = False
        buffered_messages: list[Message] = []

        async def capture_send(message: Message) -> None:
            nonlocal response_status, response_headers, response_too_large, response_sent
            if message["type"] == "http.response.start":
                response_status = message["status"]
                response_headers = [(name.lower(), value) for name, value in message.get("headers", [])
                                    if name.lower() == b"content-type"]
            elif message["type"] == "http.response.body" and not response_too_large:
                response_body.extend(message.get("body", b""))
                if len(response_body) > _MAX_CACHED_RESPONSE_BYTES:
                    response_body.clear()
                    response_too_large = True
            if response_too_large:
                if not response_sent:
                    for buffered in buffered_messages:
                        await send(buffered)
                    buffered_messages.clear()
                    response_sent = True
                await send(message)
            elif not response_sent:
                buffered_messages.append(message)
            else:
                await send(message)

        heartbeat = asyncio.create_task(self._renew_pending(redis_key, owner))
        try:
            await self.app(scope, replay_receive, capture_send)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

        cache_saved = False
        try:
            if 400 <= response_status < 500:
                released = bool(await self.redis.eval(_RELEASE_IF_OWNER, 1, redis_key, owner))
                if not released:
                    raise RedisError("The idempotency reservation could not be released.")
                for buffered in buffered_messages:
                    await send(buffered)
                return
            if not response_too_large:
                record = json.dumps({
                    "state": "complete", "owner": owner, "request_hash": request_hash,
                    "status": response_status,
                    "headers": [[name.decode("latin-1"), value.decode("latin-1")] for name, value in response_headers],
                    "body": base64.b64encode(response_body).decode("ascii"),
                }, separators=(",", ":"))
                cache_saved = bool(await self.redis.eval(
                    _COMPLETE_IF_OWNER, 1, redis_key, owner, record, self.ttl_seconds,
                ))
        except (RedisError, OSError, TypeError, ValueError):
            cache_saved = False
        if not cache_saved and not response_sent:
            await JSONResponse(
                {"detail": "API idempotency result could not be stored; retry with the same key."},
                status_code=503, headers={"Retry-After": "1"},
            )(scope, receive, send)
            return
        if not response_sent:
            for buffered in buffered_messages:
                await send(buffered)

    @staticmethod
    def _decode_record(stored: bytes | str) -> dict[str, Any]:
        record = json.loads(stored.decode("utf-8") if isinstance(stored, bytes) else stored)
        if not isinstance(record, dict) or record.get("state") not in {"pending", "complete"}:
            raise ValueError("Invalid idempotency record.")
        if (not isinstance(record.get("owner"), str) or not record["owner"]
                or not isinstance(record.get("request_hash"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", record["request_hash"])):
            raise ValueError("Invalid idempotency record metadata.")
        if record["state"] == "complete":
            if (type(record.get("status")) is not int or not 100 <= record["status"] <= 599
                    or not isinstance(record.get("headers"), list)
                    or any(not isinstance(pair, list) or len(pair) != 2 or pair[0] != "content-type"
                           or not isinstance(pair[1], str) for pair in record["headers"])):
                raise ValueError("Invalid cached HTTP response metadata.")
            body = record.get("body")
            if not isinstance(body, str):
                raise ValueError("Invalid cached HTTP response body.")
            try:
                decoded_body = base64.b64decode(body, validate=True)
            except (binascii.Error, ValueError) as error:
                raise ValueError("Invalid cached HTTP response encoding.") from error
            if len(decoded_body) > _MAX_CACHED_RESPONSE_BYTES:
                raise ValueError("Cached HTTP response exceeds the replay limit.")
        return record

    async def _renew_pending(self, redis_key: str, owner: str) -> None:
        if self.redis is None:
            return
        while True:
            await asyncio.sleep(_PENDING_RENEW_INTERVAL_SECONDS)
            try:
                await self.redis.eval(_RENEW_IF_OWNER, 1, redis_key, owner, _PENDING_LEASE_SECONDS)
            except (RedisError, OSError, TypeError, ValueError):
                continue

    @staticmethod
    async def _replay(record: dict[str, Any], send: Send) -> None:
        body = base64.b64decode(record["body"], validate=True)
        await send({
            "type": "http.response.start", "status": int(record["status"]),
            "headers": [(name.encode("latin-1"), value.encode("latin-1")) for name, value in record["headers"]],
        })
        await send({"type": "http.response.body", "body": body, "more_body": False})
