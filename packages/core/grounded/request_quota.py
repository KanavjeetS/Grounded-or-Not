"""Shared tenant request quotas backed by Redis-compatible storage."""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any
from urllib.parse import urlsplit

from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_PUBLIC_PATHS = frozenset({"/health/live", "/health/ready"})
_PREFIX_PATTERN = re.compile(r"[A-Za-z0-9:_-]{1,128}\Z")
_ROUTE_TEMPLATE = re.compile(r"^/v1/batches/[0-9a-f]{32}(/items|/cancel)?\Z")
_TAKE_QUOTA = """
local count = redis.call('INCRBY', KEYS[1], ARGV[2])
if count == tonumber(ARGV[2]) then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return {count, redis.call('TTL', KEYS[1])}
"""


def _positive_integer(name: str, value: str, maximum: int) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer in the range 1–{maximum}.") from error
    if parsed < 1 or parsed > maximum:
        raise RuntimeError(f"{name} must be an integer in the range 1–{maximum}.")
    return parsed


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in quota configuration.")
        result[key] = value
    return result


def configured_request_quota() -> tuple[str, int, int, str, dict[str, int], dict[str, str], dict[str, int]] | None:
    """Return the external quota backend configuration, or disable quotas."""
    redis_url = os.environ.get("GROUNDED_API_QUOTA_REDIS_URL", "").strip()
    raw_limit = os.environ.get("GROUNDED_API_QUOTA_MAX_REQUESTS", "").strip()
    raw_tier_limits = os.environ.get("GROUNDED_API_QUOTA_TIER_LIMITS_JSON", "").strip()
    raw_tenant_tiers = os.environ.get("GROUNDED_API_QUOTA_TENANT_TIERS_JSON", "").strip()
    raw_route_costs = os.environ.get("GROUNDED_API_QUOTA_ROUTE_COSTS_JSON", "").strip()
    if not redis_url and not raw_limit:
        if raw_tier_limits or raw_tenant_tiers or raw_route_costs:
            raise RuntimeError("API quota tiers and route costs require shared quotas to be enabled.")
        return None
    if not redis_url or not raw_limit:
        raise RuntimeError(
            "Configure both GROUNDED_API_QUOTA_REDIS_URL and GROUNDED_API_QUOTA_MAX_REQUESTS to enable API quotas."
        )
    try:
        parsed_url = urlsplit(redis_url)
    except ValueError as error:
        raise RuntimeError("GROUNDED_API_QUOTA_REDIS_URL must be a valid redis:// or rediss:// URL.") from error
    if parsed_url.scheme not in {"redis", "rediss"} or not parsed_url.hostname:
        raise RuntimeError("GROUNDED_API_QUOTA_REDIS_URL must be a redis:// or rediss:// URL with a host.")
    maximum = _positive_integer("GROUNDED_API_QUOTA_MAX_REQUESTS", raw_limit, 1_000_000)
    window = _positive_integer(
        "GROUNDED_API_QUOTA_WINDOW_SECONDS",
        os.environ.get("GROUNDED_API_QUOTA_WINDOW_SECONDS", "60"),
        86_400,
    )
    prefix = os.environ.get("GROUNDED_API_QUOTA_KEY_PREFIX", "grounded:api:quota").strip()
    if not _PREFIX_PATTERN.fullmatch(prefix):
        raise RuntimeError("GROUNDED_API_QUOTA_KEY_PREFIX must be 1–128 letters, digits, colons, underscores, or hyphens.")
    if bool(raw_tier_limits) != bool(raw_tenant_tiers):
        raise RuntimeError(
            "Configure both GROUNDED_API_QUOTA_TIER_LIMITS_JSON and GROUNDED_API_QUOTA_TENANT_TIERS_JSON."
        )
    tier_limits: dict[str, int] = {}
    tenant_tiers: dict[str, str] = {}
    route_costs: dict[str, int] = {}
    if raw_tier_limits and raw_tenant_tiers:
        try:
            limits_value = json.loads(raw_tier_limits, object_pairs_hook=_unique_json_object)
            tenants_value = json.loads(raw_tenant_tiers, object_pairs_hook=_unique_json_object)
        except ValueError as error:
            raise RuntimeError("API quota tier configuration must contain valid JSON objects with unique keys.") from error
        if (not isinstance(limits_value, dict) or not limits_value
                or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name)
                       or type(limit) is not int or not 1 <= limit <= 1_000_000
                       for name, limit in limits_value.items())):
            raise RuntimeError("GROUNDED_API_QUOTA_TIER_LIMITS_JSON must map tier names to limits from 1 to 1000000.")
        if (not isinstance(tenants_value, dict) or not tenants_value
                or any(not isinstance(tenant, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant)
                       or not isinstance(tier, str) or tier not in limits_value
                       for tenant, tier in tenants_value.items())):
            raise RuntimeError("GROUNDED_API_QUOTA_TENANT_TIERS_JSON must map tenant IDs to configured tiers.")
        tier_limits = limits_value
        tenant_tiers = tenants_value
    if raw_route_costs:
        try:
            costs_value = json.loads(raw_route_costs, object_pairs_hook=_unique_json_object)
        except ValueError as error:
            raise RuntimeError("GROUNDED_API_QUOTA_ROUTE_COSTS_JSON must contain a valid JSON object with unique keys.") from error
        if (not isinstance(costs_value, dict)
                or any(not isinstance(path, str) or not re.fullmatch(r"/v1/[a-z0-9_/{}/-]+", path)
                       or type(cost) is not int or not 1 <= cost <= 1000
                       for path, cost in costs_value.items())):
            raise RuntimeError("GROUNDED_API_QUOTA_ROUTE_COSTS_JSON must map API route paths to costs from 1 to 1000.")
        route_costs = costs_value
    return redis_url, maximum, window, prefix, tier_limits, tenant_tiers, route_costs


class RequestQuotaMiddleware:
    """Apply an atomic per-tenant fixed-window quota across API replicas."""

    def __init__(
        self, app: ASGIApp,
        config: tuple[str, int, int, str, dict[str, int], dict[str, str], dict[str, int]] | None,
    ) -> None:
        self.app = app
        self.maximum = config[1] if config else 0
        self.window_seconds = config[2] if config else 0
        self.key_prefix = config[3] if config else ""
        self.tier_limits = config[4] if config else {}
        self.tenant_tiers = config[5] if config else {}
        self.route_costs = config[6] if config else {}
        self.redis = Redis.from_url(
            config[0], socket_connect_timeout=1, socket_timeout=1, retry_on_timeout=False
        ) if config else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            try:
                await self.app(scope, receive, send)
            finally:
                if self.redis is not None:
                    await self.redis.aclose()
            return
        if (scope["type"] != "http" or self.redis is None or scope.get("path") in _PUBLIC_PATHS
                or scope.get("method") == "OPTIONS"):
            await self.app(scope, receive, send)
            return

        state: dict[str, Any] = scope.get("state", {})
        tenant_id = state.get("tenant_id")
        if not isinstance(tenant_id, str):
            response = JSONResponse({"detail": "Authenticated tenant identity is unavailable."}, status_code=503,
                                    headers={"Retry-After": "1"})
            await response(scope, receive, send)
            return
        tenant_hash = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
        key = f"{self.key_prefix}:{tenant_hash}"
        tier = self.tenant_tiers.get(tenant_id)
        maximum = self.tier_limits.get(tier, self.maximum) if tier else self.maximum
        path = scope.get("path", "")
        template_match = _ROUTE_TEMPLATE.fullmatch(path)
        route = f"/v1/batches/{{batch_id}}{template_match.group(1) or ''}" if template_match else path
        cost = self.route_costs.get(route, 1)
        try:
            result = await self.redis.eval(_TAKE_QUOTA, 1, key, self.window_seconds, cost)
            count, ttl = int(result[0]), int(result[1])
        except (RedisError, OSError, TypeError, ValueError, IndexError):
            response = JSONResponse(
                {"detail": "API quota service is temporarily unavailable."}, status_code=503,
                headers={"Retry-After": "1"},
            )
            await response(scope, receive, send)
            return

        remaining = max(0, maximum - count)
        reset_after = max(1, ttl)
        quota_headers = [
            (b"ratelimit-limit", str(maximum).encode("ascii")),
            (b"ratelimit-remaining", str(remaining).encode("ascii")),
            (b"ratelimit-reset", str(reset_after).encode("ascii")),
        ]
        if count > maximum:
            quota_headers.append((b"retry-after", str(reset_after).encode("ascii")))
            response = JSONResponse(
                {"detail": "Tenant API request quota exceeded."}, status_code=429, headers=dict(
                    (name.decode("ascii"), value.decode("ascii")) for name, value in quota_headers
                ),
            )
            await response(scope, receive, send)
            return

        async def quota_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + quota_headers
            await send(message)

        await self.app(scope, receive, quota_send)
