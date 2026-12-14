"""Optional shared-key, tenant-key, or OIDC bearer authentication for API routes."""

from __future__ import annotations

from datetime import datetime, timezone
import hmac
import hashlib
import json
import os
import re
from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from grounded.auth_scopes import ALLOWED_API_SCOPES
from grounded.oidc_auth import (
    InvalidOIDCToken, OIDCAuthenticator, OIDCProviderUnavailable, configured_oidc_authenticator,
)

_API_KEY_PATTERN = re.compile(r"[A-Za-z0-9._~+-]{32,512}\Z")
_KEY_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_TOKEN_HASH_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_OIDC_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}\Z")
_RFC3339_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)\Z")
_PUBLIC_PATHS = frozenset({"/health/live", "/health/ready"})
_ROUTE_SCOPES: dict[tuple[str, str], tuple[str, ...]] = {
    ("POST", "/v1/verify"): ("verification:run",),
    ("POST", "/v1/policy/compile"): ("policy:prepare",),
    ("POST", "/v1/guardrail"): ("verification:run",),
    ("POST", "/v1/guardrail/active"): ("policy:read", "verification:run"),
    ("POST", "/v1/replay/active"): ("policy:read", "verification:run"),
    ("POST", "/v1/model-review"): ("verification:run",),
    ("POST", "/v1/duration-comparison"): ("verification:run",),
    ("POST", "/v1/ensemble-diagnostic"): ("verification:run",),
    ("POST", "/v1/grounding-diagnostic"): ("verification:run",),
    ("POST", "/v1/replay"): ("verification:run",),
    ("POST", "/v1/batches"): ("verification:run",),
    ("POST", "/v1/snapshot-diff"): ("policy:read",),
    ("GET", "/v1/impact-reviews"): ("policy:read",),
    ("POST", "/v1/impact-reviews"): ("policy:prepare",),
    ("DELETE", "/v1/impact-reviews"): ("policy:prepare",),
    ("GET", "/v1/impact-reviews/holds"): ("policy:retention",),
    ("GET", "/v1/impact-reviews/holds/audit"): ("policy:retention",),
    ("GET", "/v1/impact-reviews/retention/audit"): ("policy:retention",),
    ("POST", "/v1/impact-reviews/holds"): ("policy:retention",),
    ("POST", "/v1/impact-reviews/holds/{digest}/release"): ("policy:retention",),
    ("POST", "/v1/publication-readiness"): ("policy:prepare",),
    ("POST", "/v1/approval-message"): ("policy:prepare",),
    ("POST", "/v1/policy-publication"): ("policy:publish",),
    ("POST", "/v1/policy-publication/verify"): ("policy:read",),
    ("POST", "/v1/policy-publication/proof"): ("policy:read",),
    ("POST", "/v1/policy-publication/proof/verify"): ("policy:read",),
    ("POST", "/v1/policy-store/install"): ("policy:install",),
    ("POST", "/v1/policy-store/inspect"): ("policy:read",),
    ("POST", "/v1/policy-store/backup"): ("policy:read",),
    ("POST", "/v1/policy-store/anchor"): ("policy:read",),
    ("POST", "/v1/policy-store/anchor/verify"): ("policy:read",),
    ("POST", "/v1/policy-store/restore"): ("policy:restore",),
    ("POST", "/v1/policy-store/activate"): ("policy:activate",),
    ("POST", "/v1/policy-store/resolve"): ("policy:read",),
    ("POST", "/v1/policy-store/claim-diagnostic"): ("policy:read", "verification:run"),
    ("POST", "/v1/policy-store/phrase-diagnostic"): ("policy:read", "verification:run"),
    ("POST", "/v1/snapshot-review"): ("verification:run",),
    ("POST", "/v1/evidence"): ("verification:run",),
    ("POST", "/v1/eval"): ("evaluation:run",),
    ("POST", "/v1/retrieval-evaluation"): ("evaluation:run",),
    ("POST", "/v1/review-agreement"): ("review:read",),
    ("POST", "/v1/review-adjudication"): ("review:adjudicate",),
    ("POST", "/v1/review-adjudication/verify"): ("review:read",),
    ("POST", "/v1/search"): ("verification:run",),
    ("POST", "/v1/action-analysis"): ("verification:run",),
    ("POST", "/v1/claim-diagnostic"): ("verification:run",),
    ("POST", "/v1/policy-test-candidates"): ("policy:prepare",),
    ("POST", "/v1/policy-tests/run"): ("policy:prepare",),
    ("POST", "/v1/policy-clause-span"): ("policy:prepare",),
}


class APIKeyAuthMiddleware:
    """Authenticate one local key or tenant-scoped hashed keys; health probes remain public."""

    def __init__(self, app: ASGIApp, api_key: str | None = None, *, use_environment: bool = True) -> None:
        self.app = app
        self.tenant_keys: tuple[tuple[str, str, str, frozenset[str], datetime | None], ...] = ()
        self.tenant_key_auth = False
        self.oidc_authenticator: OIDCAuthenticator | None = None
        configured_key = api_key
        if configured_key is None and use_environment:
            environment_key = os.environ.get("GROUNDED_API_KEY") or None
            key_file = os.environ.get("GROUNDED_API_KEY_FILE") or None
            tenant_keys_file = os.environ.get("GROUNDED_API_TENANT_KEYS_FILE") or None
            oidc_configured = any((os.environ.get(name) or "").strip() for name in (
                "GROUNDED_OIDC_ISSUER", "GROUNDED_OIDC_AUDIENCE", "GROUNDED_OIDC_JWKS_URL",
            ))
            configured_sources = sum(bool(value) for value in (
                environment_key, key_file, tenant_keys_file, oidc_configured,
            ))
            if configured_sources > 1:
                raise ValueError(
                    "Configure only one of the shared API key, tenant key file, or OIDC authentication modes."
                )
            if oidc_configured:
                self.oidc_authenticator = configured_oidc_authenticator()
            if tenant_keys_file:
                tenant_keys_path = Path(tenant_keys_file).expanduser()
                if not tenant_keys_path.is_absolute():
                    raise ValueError("GROUNDED_API_TENANT_KEYS_FILE must be an absolute path.")
                self.tenant_keys = _load_tenant_keys(tenant_keys_path)
                self.tenant_key_auth = True
                configured_key = None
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
        if scope["type"] != "http" or scope.get("path") in _PUBLIC_PATHS or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return

        authorization = Headers(scope=scope).get("authorization", "")
        scheme, separator, credential = authorization.partition(" ")
        try:
            supplied_key = credential.encode("ascii") if separator and scheme.lower() == "bearer" else b""
        except UnicodeEncodeError:
            supplied_key = b""
        tenant_id = "local"
        key_id = "local"
        scopes = frozenset({"api:admin"})
        key_expires_at: datetime | None = None
        tenant_scoped_auth = self.tenant_key_auth or self.oidc_authenticator is not None
        authenticated = self.api_key is None and not tenant_scoped_auth
        if self.tenant_key_auth and supplied_key and len(supplied_key) <= 512 and _API_KEY_PATTERN.fullmatch(credential):
            supplied_hash = hashlib.sha256(supplied_key).hexdigest()
            now = datetime.now(timezone.utc)
            for configured_hash, configured_tenant_id, configured_key_id, configured_scopes, expires_at in self.tenant_keys:
                if hmac.compare_digest(supplied_hash, configured_hash):
                    if expires_at is not None and now >= expires_at:
                        continue
                    tenant_id = configured_tenant_id
                    key_id = configured_key_id
                    scopes = configured_scopes
                    key_expires_at = expires_at
                    authenticated = True
        elif self.api_key is not None and hmac.compare_digest(supplied_key, self.api_key):
            authenticated = True
        elif (self.oidc_authenticator is not None and len(credential) <= 8192
              and _OIDC_TOKEN_PATTERN.fullmatch(credential)):
            try:
                identity = await self.oidc_authenticator.authenticate(credential)
            except OIDCProviderUnavailable:
                response = JSONResponse(
                    {"detail": "OIDC signing-key service is temporarily unavailable."},
                    status_code=503,
                    headers={"Retry-After": "1"},
                )
                await response(scope, receive, send)
                return
            except InvalidOIDCToken:
                authenticated = False
            else:
                tenant_id = identity.tenant_id
                key_id = identity.key_id
                scopes = identity.scopes
                key_expires_at = identity.expires_at
                authenticated = True

        if authenticated:
            if self.api_key is not None:
                key_id = "shared"
            required_scopes = _required_scopes(scope.get("method", "GET"), scope.get("path", ""))
            if tenant_scoped_auth and "api:admin" not in scopes and not set(required_scopes).issubset(scopes):
                response = JSONResponse(
                    {"detail": "Tenant API key lacks the required scope.", "required_scopes": list(required_scopes)},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
            state = dict(scope.get("state", {}))
            auth_mode = (
                "tenant_key" if self.tenant_key_auth else "oidc" if self.oidc_authenticator is not None
                else "shared_key" if self.api_key is not None else "local"
            )
            state.update({"tenant_id": tenant_id, "tenant_scoped": tenant_scoped_auth,
                          "api_key_id": key_id, "api_scopes": sorted(scopes),
                          "api_key_expires_at": key_expires_at.isoformat().replace("+00:00", "Z")
                          if key_expires_at is not None else None,
                          "auth_mode": auth_mode})
            scope["state"] = state
            await self.app(scope, receive, send)
            return

        response = JSONResponse(
            {"detail": "Not authenticated"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)


def _required_scopes(method: str, path: str) -> tuple[str, ...]:
    if path == "/v1/auth/identity" and method.upper() == "GET":
        return ()
    if path in {"/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"}:
        return ("api:discover",)
    if path.startswith("/v1/batches/") and method.upper() in {"GET", "POST", "DELETE"}:
        return ("verification:run",)
    if (path.startswith("/v1/impact-reviews/holds/") and path.endswith("/release")
            and method.upper() == "POST"):
        return ("policy:retention",)
    if path == "/v1/batches" and method.upper() == "GET":
        return ("verification:run",)
    return _ROUTE_SCOPES.get((method.upper(), path), ("api:admin",))


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate key in tenant key configuration: {key}")
        result[key] = value
    return result


def _load_tenant_keys(path: Path) -> tuple[tuple[str, str, str, frozenset[str], datetime | None], ...]:
    try:
        with path.open("rb") as key_file:
            raw = key_file.read(65_537)
    except OSError as error:
        raise ValueError("Unable to read GROUNDED_API_TENANT_KEYS_FILE.") from error
    if len(raw) > 65_536:
        raise ValueError("GROUNDED_API_TENANT_KEYS_FILE must not exceed 64 KiB.")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as error:
        raise ValueError("GROUNDED_API_TENANT_KEYS_FILE must contain valid JSON without duplicate keys.") from error
    if (not isinstance(document, dict) or set(document) != {"schema_version", "keys"}
            or document.get("schema_version") != "1" or not isinstance(document.get("keys"), list)
            or not document["keys"] or len(document["keys"]) > 1000):
        raise ValueError("Tenant key configuration must contain schema_version '1' and 1–1000 keys.")
    keys: list[tuple[str, str, str, frozenset[str], datetime | None]] = []
    seen_ids: set[str] = set()
    seen_hashes: set[str] = set()
    for entry in document["keys"]:
        if not isinstance(entry, dict) or set(entry) not in (
            {"key_id", "tenant_id", "token_sha256", "scopes"},
            {"key_id", "tenant_id", "token_sha256", "scopes", "expires_at"},
        ):
            raise ValueError("Each tenant key must contain key_id, tenant_id, token_sha256, scopes, and optional expires_at.")
        key_id = entry["key_id"]
        tenant_id = entry["tenant_id"]
        token_hash = entry["token_sha256"]
        raw_scopes = entry["scopes"]
        raw_expiration = entry.get("expires_at")
        if not isinstance(key_id, str) or not _KEY_ID_PATTERN.fullmatch(key_id):
            raise ValueError("Tenant key IDs must contain 1–64 letters, digits, underscores, or hyphens.")
        if not isinstance(tenant_id, str) or not _TENANT_ID_PATTERN.fullmatch(tenant_id):
            raise ValueError("Tenant IDs must be safe 1–64 character path segments.")
        if not isinstance(token_hash, str) or not _TOKEN_HASH_PATTERN.fullmatch(token_hash):
            raise ValueError("Tenant token_sha256 values must be lowercase SHA-256 hex digests.")
        expires_at: datetime | None = None
        if "expires_at" in entry:
            if not isinstance(raw_expiration, str) or not _RFC3339_PATTERN.fullmatch(raw_expiration):
                raise ValueError("Tenant key expires_at must be an RFC 3339 date-time with an explicit UTC offset.")
            try:
                expires_at = datetime.fromisoformat(raw_expiration.replace("Z", "+00:00")).astimezone(timezone.utc)
            except ValueError as error:
                raise ValueError("Tenant key expires_at must be a valid RFC 3339 date-time.") from error
        if (not isinstance(raw_scopes, list) or not raw_scopes
                or any(not isinstance(item, str) or item not in ALLOWED_API_SCOPES for item in raw_scopes)
                or len(set(raw_scopes)) != len(raw_scopes)
                or ("api:admin" in raw_scopes and len(raw_scopes) != 1)):
            raise ValueError("Tenant scopes must be a nonempty unique list of supported scopes; api:admin must stand alone.")
        if key_id in seen_ids or token_hash in seen_hashes:
            raise ValueError("Tenant key IDs and token hashes must be unique.")
        seen_ids.add(key_id)
        seen_hashes.add(token_hash)
        keys.append((token_hash, tenant_id, key_id, frozenset(raw_scopes), expires_at))
    return tuple(keys)
