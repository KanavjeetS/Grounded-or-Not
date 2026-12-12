"""Validate OIDC-issued bearer access tokens for API tenant identity."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import os
import re
from urllib.parse import urlsplit

import jwt
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError, PyJWKClientError, PyJWTError
from grounded.auth_scopes import ALLOWED_API_SCOPES

_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_ALLOWED_ALGORITHMS = frozenset({"RS256", "ES256"})


class InvalidOIDCToken(Exception):
    """The bearer token is not valid for this API."""


class OIDCProviderUnavailable(Exception):
    """The configured OIDC signing-key endpoint could not be reached."""


@dataclass(frozen=True)
class OIDCIdentity:
    tenant_id: str
    key_id: str
    scopes: frozenset[str]
    expires_at: datetime


def _required_https_url(name: str, value: str, *, allow_query: bool) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        parsed.port  # Validate malformed ports during configuration loading.
    except ValueError as error:
        raise ValueError(f"{name} must be a valid HTTPS URL.") from error
    if (parsed.scheme != "https" or not hostname or parsed.username or parsed.password or parsed.fragment
            or (not allow_query and parsed.query)):
        raise ValueError(f"{name} must be a valid HTTPS URL without credentials or fragments.")
    return value


def configured_oidc_authenticator(*, audience_override: str | None = None) -> OIDCAuthenticator | None:
    issuer = os.environ.get("GROUNDED_OIDC_ISSUER", "").strip()
    audience = (audience_override or os.environ.get("GROUNDED_OIDC_AUDIENCE", "")).strip()
    jwks_url = os.environ.get("GROUNDED_OIDC_JWKS_URL", "").strip()
    configured = (bool(issuer), bool(audience), bool(jwks_url))
    if not any(configured):
        return None
    if not all(configured):
        raise ValueError("Set GROUNDED_OIDC_ISSUER, GROUNDED_OIDC_AUDIENCE, and GROUNDED_OIDC_JWKS_URL together.")
    if audience_override is not None and (not audience_override.strip() or len(audience_override) > 512):
        raise ValueError("OIDC audience override must contain 1–512 characters.")
    issuer = _required_https_url("GROUNDED_OIDC_ISSUER", issuer, allow_query=False)
    jwks_url = _required_https_url("GROUNDED_OIDC_JWKS_URL", jwks_url, allow_query=True)
    tenant_claim = os.environ.get("GROUNDED_OIDC_TENANT_CLAIM", "tenant_id").strip()
    scopes_claim = os.environ.get("GROUNDED_OIDC_SCOPES_CLAIM", "grounded_scopes").strip()
    if not tenant_claim or len(tenant_claim) > 128 or not scopes_claim or len(scopes_claim) > 128:
        raise ValueError("OIDC tenant and scopes claim names must contain 1–128 characters.")
    raw_algorithms = os.environ.get("GROUNDED_OIDC_ALGORITHMS", "RS256")
    algorithms = tuple(dict.fromkeys(value.strip() for value in raw_algorithms.split(",") if value.strip()))
    if not algorithms or not set(algorithms).issubset(_ALLOWED_ALGORITHMS):
        raise ValueError("GROUNDED_OIDC_ALGORITHMS may contain only RS256 and ES256.")
    raw_cache_seconds = os.environ.get("GROUNDED_OIDC_JWKS_CACHE_SECONDS", "300")
    try:
        cache_seconds = int(raw_cache_seconds)
    except ValueError as error:
        raise ValueError("GROUNDED_OIDC_JWKS_CACHE_SECONDS must be between 1 and 3600.") from error
    if not 1 <= cache_seconds <= 3600:
        raise ValueError("GROUNDED_OIDC_JWKS_CACHE_SECONDS must be between 1 and 3600.")
    return OIDCAuthenticator(
        issuer=issuer,
        audience=audience,
        jwks_url=jwks_url,
        tenant_claim=tenant_claim,
        scopes_claim=scopes_claim,
        algorithms=algorithms,
        cache_seconds=cache_seconds,
    )


class OIDCAuthenticator:
    def __init__(self, *, issuer: str, audience: str, jwks_url: str, tenant_claim: str,
                 scopes_claim: str, algorithms: tuple[str, ...], cache_seconds: int) -> None:
        self.issuer = issuer
        self.audience = audience
        self.tenant_claim = tenant_claim
        self.scopes_claim = scopes_claim
        self.algorithms = algorithms
        self.jwks = PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=cache_seconds, timeout=3)

    async def authenticate(self, token: str) -> OIDCIdentity:
        try:
            signing_key = await asyncio.to_thread(self.jwks.get_signing_key_from_jwt, token)
        except PyJWKClientConnectionError as error:
            raise OIDCProviderUnavailable from error
        except (PyJWKClientError, PyJWTError, ValueError, TypeError) as error:
            raise InvalidOIDCToken from error

        try:
            claims = await asyncio.to_thread(
                jwt.decode,
                token,
                signing_key.key,
                algorithms=list(self.algorithms),
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["aud", "exp", "iss", "sub"]},
            )
        except (PyJWTError, ValueError, TypeError) as error:
            raise InvalidOIDCToken from error

        subject = claims.get("sub")
        tenant_id = claims.get(self.tenant_claim)
        expiration = claims.get("exp")
        if (not isinstance(subject, str) or not subject or len(subject) > 512
                or not isinstance(tenant_id, str) or not _TENANT_ID_PATTERN.fullmatch(tenant_id)
                or isinstance(expiration, bool) or not isinstance(expiration, (int, float))):
            raise InvalidOIDCToken
        try:
            expires_at = datetime.fromtimestamp(expiration, tz=timezone.utc)
        except (OverflowError, OSError, ValueError) as error:
            raise InvalidOIDCToken from error

        raw_scopes = claims.get(self.scopes_claim, [])
        if isinstance(raw_scopes, str):
            scope_values = raw_scopes.split()
        elif isinstance(raw_scopes, list) and all(isinstance(value, str) for value in raw_scopes):
            scope_values = raw_scopes
        else:
            raise InvalidOIDCToken
        scopes = frozenset(value for value in scope_values if value in ALLOWED_API_SCOPES)
        if "api:admin" in scopes and len(scopes) != 1:
            raise InvalidOIDCToken
        client_id = claims.get("client_id") or claims.get("azp") or subject
        if not isinstance(client_id, str) or not client_id or len(client_id) > 512:
            raise InvalidOIDCToken
        return OIDCIdentity(tenant_id, client_id, scopes, expires_at)
