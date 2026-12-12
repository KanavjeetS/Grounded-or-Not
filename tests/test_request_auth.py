from __future__ import annotations

from hashlib import sha256
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from grounded.request_auth import APIKeyAuthMiddleware, _required_scopes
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


@pytest.mark.parametrize("value", ["short", "contains spaces and more length than required", "x" * 513, "x" * 31])
def test_invalid_configured_keys_fail_closed(value: str) -> None:
    with pytest.raises(ValueError, match="GROUNDED_API_KEY"):
        APIKeyAuthMiddleware(lambda *_: None, api_key=value)
