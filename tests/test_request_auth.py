from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from grounded.api import app as api_app
from grounded.request_auth import APIKeyAuthMiddleware, _required_scopes
from grounded.oidc_auth import OIDCIdentity
from grounded.request_ids import RequestIDMiddleware

API_KEY = "x" * 40


def make_app(api_key: str | None = API_KEY, *, use_environment: bool = True) -> FastAPI:
    app = FastAPI()
    app.add_middleware(APIKeyAuthMiddleware, api_key=api_key, use_environment=use_environment)
    app.add_middleware(RequestIDMiddleware)

    @app.get("/v1/private")
    def private() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        return {"status": "ready"}

    @app.post("/v1/policy-store/restore")
    def restore() -> dict[str, str]:
        return {"status": "restored"}

    return app


def test_api_key_protects_routes_and_preserves_request_id() -> None:
    with TestClient(make_app()) as client:
        denied = client.get("/v1/private", headers={"x-request-id": "request.auth-1"})
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == "Bearer"
        assert denied.headers["x-request-id"] == "request.auth-1"
        assert denied.json() == {"detail": "Not authenticated"}

        wrong = client.get("/v1/private", headers={"authorization": "Bearer wrong-key"})
        assert wrong.status_code == 401
        allowed = client.get("/v1/private", headers={"authorization": f"Bearer {API_KEY}"})
        assert allowed.status_code == 200
        assert allowed.json() == {"status": "ok"}


def test_health_probe_remains_public_when_api_key_is_configured() -> None:
    with TestClient(make_app()) as client:
        response = client.get("/health/ready")
    assert response.status_code == 200


def test_policy_store_restore_requires_dedicated_scope() -> None:
    assert _required_scopes("POST", "/v1/policy-store/restore") == ("policy:restore",)
    assert _required_scopes("POST", "/v1/policy-clause-span") == ("policy:prepare",)


def test_every_api_route_has_an_explicit_non_admin_scope() -> None:
    assert _required_scopes("POST", "/v1/policy/compile") == ("policy:prepare",)
    assert _required_scopes("POST", "/v1/retrieval-evaluation") == ("evaluation:run",)

    unclassified = {
        (method, route.path)
        for route in api_app.routes
        if isinstance(getattr(route, "path", None), str) and route.path.startswith("/v1/")
        for method in getattr(route, "methods", set())
        if _required_scopes(method, route.path) == ("api:admin",)
    }
    assert not unclassified, f"API routes missing an explicit scope: {sorted(unclassified)}"


def test_tenant_restore_route_requires_policy_restore_scope(tmp_path, monkeypatch) -> None:
    token = "tenant-key-for-policy-restore-scope-test"
    config_path = tmp_path / "tenant-api-keys.json"
    config = {"schema_version": "1", "keys": [{
        "key_id": "restore-test", "tenant_id": "tenant-a",
        "token_sha256": sha256(token.encode("ascii")).hexdigest(), "scopes": ["policy:read"],
    }]}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.delenv("GROUNDED_API_KEY", raising=False)
    monkeypatch.setenv("GROUNDED_API_TENANT_KEYS_FILE", str(config_path))
    with TestClient(make_app(api_key=None)) as client:
        denied = client.post("/v1/policy-store/restore", headers={"authorization": f"Bearer {token}"}, json={})
    assert denied.status_code == 403
    assert denied.json()["required_scopes"] == ["policy:restore"]

    config["keys"][0]["scopes"] = ["policy:restore"]
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with TestClient(make_app(api_key=None)) as client:
        allowed = client.post("/v1/policy-store/restore", headers={"authorization": f"Bearer {token}"}, json={})
    assert allowed.status_code == 200


def test_api_key_auth_can_be_disabled_for_local_development() -> None:
    with TestClient(make_app(None, use_environment=False)) as client:
        response = client.get("/v1/private")
    assert response.status_code == 200


def test_oidc_role_mapped_scopes_enforce_route_permissions() -> None:
    app = FastAPI()

    @app.post("/v1/verify")
    def verify() -> dict[str, str]:
        return {"status": "verified"}

    @app.post("/v1/eval")
    def evaluate() -> dict[str, str]:
        return {"status": "evaluated"}

    @app.get("/v1/batches")
    def batches() -> dict[str, str]:
        return {"status": "listed"}

    class RoleMappedAuthenticator:
        async def authenticate(self, token: str) -> OIDCIdentity:
            assert token == "header.payload.signature"
            return OIDCIdentity(
                tenant_id="tenant-a", key_id="user-1",
                scopes=frozenset({"verification:run"}),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            )

    auth = APIKeyAuthMiddleware(app, api_key=None, use_environment=False)
    auth.oidc_authenticator = RoleMappedAuthenticator()  # type: ignore[assignment]
    with TestClient(auth) as client:
        headers = {"authorization": "Bearer header.payload.signature"}
        assert client.post("/v1/verify", headers=headers).status_code == 200
        assert client.get("/v1/batches", headers=headers).status_code == 200
        denied = client.post("/v1/eval", headers=headers)

    assert denied.status_code == 403
    assert denied.json()["required_scopes"] == ["evaluation:run"]


@pytest.mark.parametrize("value", ["short", "contains spaces and more length than required", "x" * 513, "x" * 31])
def test_invalid_configured_keys_fail_closed(value: str) -> None:
    with pytest.raises(ValueError, match="GROUNDED_API_KEY"):
        APIKeyAuthMiddleware(lambda *_: None, api_key=value)
