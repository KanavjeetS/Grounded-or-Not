from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from grounded.oidc_auth import (
    InvalidOIDCToken,
    OIDCAuthenticator,
    _parse_role_scope_map,
    configured_oidc_authenticator,
)


class StubJwks:
    def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
        assert token == "signed.token.value"
        return SimpleNamespace(key=object())


def make_authenticator(monkeypatch: pytest.MonkeyPatch, claims: dict[str, object]) -> OIDCAuthenticator:
    monkeypatch.setattr("grounded.oidc_auth.PyJWKClient", lambda *args, **kwargs: StubJwks())
    monkeypatch.setattr("grounded.oidc_auth.jwt.decode", lambda *args, **kwargs: claims)
    return OIDCAuthenticator(
        issuer="https://identity.example.com/", audience="grounded-api",
        jwks_url="https://identity.example.com/jwks.json", tenant_claim="tenant_id",
        scopes_claim="grounded_scopes", role_claim="groups",
        role_scope_map={
            "support-analyst": frozenset({"verification:run", "evaluation:run"}),
            "policy-reviewer": frozenset({"policy:read", "review:read"}),
        }, algorithms=("RS256",), cache_seconds=300,
    )


def claims(**overrides: object) -> dict[str, object]:
    return {
        "sub": "user-123", "tenant_id": "tenant-a", "exp": (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp(),
        **overrides,
    }


def test_oidc_role_claims_map_to_existing_scopes_and_union_direct_scopes(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_authenticator(monkeypatch, claims(
        grounded_scopes=["policy:read"], groups=["support-analyst", "unmapped-role"],
    ))

    identity = asyncio.run(auth.authenticate("signed.token.value"))

    assert identity.tenant_id == "tenant-a"
    assert identity.key_id == "user-123"
    assert identity.scopes == frozenset({"policy:read", "verification:run", "evaluation:run"})


def test_oidc_role_claim_must_be_a_string_array(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_authenticator(monkeypatch, claims(groups="support-analyst"))

    with pytest.raises(InvalidOIDCToken):
        asyncio.run(auth.authenticate("signed.token.value"))


def test_oidc_admin_scope_cannot_be_combined_across_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_authenticator(monkeypatch, claims(groups=["support-analyst", "api-admin"]))
    auth.role_scope_map = {
        "support-analyst": frozenset({"verification:run"}),
        "api-admin": frozenset({"api:admin"}),
    }

    with pytest.raises(InvalidOIDCToken):
        asyncio.run(auth.authenticate("signed.token.value"))


def test_role_scope_map_parses_and_rejects_duplicate_or_privilege_mixing() -> None:
    assert _parse_role_scope_map(
        '{"analyst":["verification:run","evaluation:run"],"admin":["api:admin"]}'
    ) == {
        "analyst": frozenset({"verification:run", "evaluation:run"}),
        "admin": frozenset({"api:admin"}),
    }
    for raw in (
        '{"analyst":["verification:run"],"analyst":["policy:read"]}',
        '{"analyst":["not-a-scope"]}',
        '{"admin":["api:admin","policy:read"]}',
        '{"analyst":[]}',
        '[]',
    ):
        with pytest.raises(ValueError, match="GROUNDED_OIDC_ROLE_SCOPE_MAP_JSON"):
            _parse_role_scope_map(raw)


def test_configured_oidc_authenticator_reads_role_claim_and_map(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROUNDED_OIDC_ISSUER", "https://identity.example.com/")
    monkeypatch.setenv("GROUNDED_OIDC_AUDIENCE", "grounded-api")
    monkeypatch.setenv("GROUNDED_OIDC_JWKS_URL", "https://identity.example.com/jwks.json")
    monkeypatch.setenv("GROUNDED_OIDC_ROLE_CLAIM", "groups")
    monkeypatch.setenv("GROUNDED_OIDC_ROLE_SCOPE_MAP_JSON", '{"support-analyst":["verification:run"]}')
    monkeypatch.setattr("grounded.oidc_auth.PyJWKClient", lambda *args, **kwargs: StubJwks())

    auth = configured_oidc_authenticator()

    assert auth is not None
    assert auth.role_claim == "groups"
    assert auth.role_scope_map == {"support-analyst": frozenset({"verification:run"})}


def test_role_mapping_cannot_be_configured_without_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GROUNDED_OIDC_ISSUER", "GROUNDED_OIDC_AUDIENCE", "GROUNDED_OIDC_JWKS_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROUNDED_OIDC_ROLE_SCOPE_MAP_JSON", '{"analyst":["verification:run"]}')

    with pytest.raises(ValueError, match="requires OIDC"):
        configured_oidc_authenticator()
