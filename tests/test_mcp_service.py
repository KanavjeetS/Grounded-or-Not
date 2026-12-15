from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from mcp.server.auth.provider import AccessToken
import pytest

from grounded.oidc_auth import InvalidOIDCToken, OIDCProviderUnavailable
import grounded_mcp.server as mcp_server
import grounded_mcp.tasks as mcp_tasks


def _token(*scopes: str, tenant_id: str = "tenant-a") -> AccessToken:
    return AccessToken(
        token="test-access-token",
        client_id="test-key",
        scopes=list(scopes),
        resource="grounded-api",
        subject="test-key",
        claims={"tenant_id": tenant_id, "key_id": "test-key"},
    )


def _create_server(monkeypatch: pytest.MonkeyPatch, *, batch_tasks: bool = False) -> Any:
    monkeypatch.setattr(
        mcp_server,
        "configured_oidc_authenticator",
        lambda **kwargs: SimpleNamespace(
            issuer="https://identity.example/",
            audience=kwargs.get("audience_override") or "grounded-api",
        ),
    )
    monkeypatch.setenv("GROUNDED_OIDC_AUDIENCE", "grounded-api")
    monkeypatch.delenv("GROUNDED_MCP_OIDC_AUDIENCE", raising=False)
    monkeypatch.setenv("GROUNDED_MCP_RESOURCE_URL", "https://mcp.example/mcp")
    monkeypatch.setenv("GROUNDED_MCP_BATCH_TASKS_ENABLED", "1" if batch_tasks else "0")
    return mcp_server.create_server()


def test_oidc_token_verifier_maps_valid_tenant_and_scopes() -> None:
    async def authenticate(token: str) -> Any:
        assert token == "signed-token"
        return SimpleNamespace(
            tenant_id="tenant-a",
            key_id="credential-7",
            scopes=frozenset({"policy:read", "verification:run"}),
        )

    verifier = mcp_server.GroundedOIDCTokenVerifier(
        SimpleNamespace(authenticate=authenticate, audience="grounded-api"),
    )
    result = asyncio.run(verifier.verify_token("signed-token"))

    assert result is not None
    assert result.scopes == ["policy:read", "verification:run"]
    assert result.resource == "grounded-api"
    assert result.claims == {"tenant_id": "tenant-a", "key_id": "credential-7"}


def test_oidc_token_verifier_rejects_invalid_token_and_propagates_outage() -> None:
    async def invalid(_: str) -> Any:
        raise InvalidOIDCToken

    async def unavailable(_: str) -> Any:
        raise OIDCProviderUnavailable

    verifier = mcp_server.GroundedOIDCTokenVerifier(
        SimpleNamespace(authenticate=invalid, audience="grounded-api"),
    )
    assert asyncio.run(verifier.verify_token("invalid")) is None

    verifier.authenticator.authenticate = unavailable
    with pytest.raises(OIDCProviderUnavailable):
        asyncio.run(verifier.verify_token("token"))


def test_mcp_server_registers_read_only_policy_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _create_server(monkeypatch)
    tools = asyncio.run(server.list_tools())

    assert {tool.name for tool in tools} == {
        "verify_active_policy",
        "lookup_policy",
        "diagnose_claim_candidate",
        "diagnose_approved_phrase",
        "explain_verdict",
    }


def test_mcp_batch_tools_require_matching_api_audience(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _create_server(monkeypatch, batch_tasks=True)
    tools = asyncio.run(server.list_tools())

    assert {tool.name for tool in tools} >= {
        "verify_batch",
        "get_batch_results",
        "verify_active_policy",
    }

    monkeypatch.setenv("GROUNDED_MCP_OIDC_AUDIENCE", "different-audience")
    with pytest.raises(RuntimeError, match="audiences to match"):
        mcp_server.create_server()


def test_mcp_server_rejects_public_http_resource_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROUNDED_MCP_RESOURCE_URL", "http://mcp.example/mcp")
    monkeypatch.setattr(
        mcp_server,
        "configured_oidc_authenticator",
        lambda **_: SimpleNamespace(issuer="https://identity.example/", audience="grounded-api"),
    )

    with pytest.raises(RuntimeError, match="HTTPS outside loopback"):
        mcp_server.create_server()


def test_required_scope_enforces_scope_and_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    token = _token("verification:run", "policy:read")
    monkeypatch.setattr(mcp_server, "get_access_token", lambda: token)

    assert mcp_server._required_scope("policy:read") is token
    with pytest.raises(ValueError, match="verification:admin"):
        mcp_server._required_scope("verification:admin")

    monkeypatch.setattr(mcp_server, "get_access_token", lambda: _token("policy:read", tenant_id="../other"))
    with pytest.raises(ValueError, match="valid tenant identity"):
        mcp_server._required_scope("policy:read")


def test_tenant_policy_directory_cannot_escape_configured_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any,
) -> None:
    root = tmp_path / "tenants"
    root.mkdir()
    (root / "tenant-a").mkdir()
    (tmp_path / "outside").mkdir()
    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(root))

    assert mcp_server._tenant_directory("GROUNDED_POLICY_STORE_DIR", "tenant-a") == root / "tenant-a"
    with pytest.raises(RuntimeError, match="outside the configured directory"):
        mcp_server._tenant_directory("GROUNDED_POLICY_STORE_DIR", "../outside")


def test_verify_active_policy_uses_authenticated_tenant_and_core_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _create_server(monkeypatch)
    token = _token("verification:run", "policy:read")
    report = {"answer_verdict": "NEEDS_REVIEW", "provenance": {"degraded": True}}
    monkeypatch.setattr(mcp_server, "get_access_token", lambda: token)
    monkeypatch.setattr(
        mcp_server,
        "_resolve_publication",
        lambda _: {"resolved": {}, "publication": {}, "snapshot": {}},
    )
    monkeypatch.setattr(
        mcp_server,
        "verify_resolved_publication",
        lambda *args, **kwargs: {
            "publication_hash": "sha256:publication",
            "snapshot_id": "snapshot-a",
            "report": report,
            "policy_diagnostics": [],
            "policy_diagnostics_truncated": False,
            "policy_coverage": {"status": "unverified"},
        },
    )
    monkeypatch.setattr(mcp_server, "decide_delivery", lambda _: {"action": "handoff"})

    result = asyncio.run(
        server.call_tool(
            "verify_active_policy",
            {"request": {"answer": "Your refund is being reviewed."}},
        ),
    )

    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["tenant_id"] == "tenant-a"
    assert result.structured_content["report"] == report
    assert result.structured_content["delivery"] == {"action": "handoff"}


def test_mcp_api_url_rejects_credentials_and_query_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROUNDED_MCP_API_URL", "https://user:password@api.example")
    with pytest.raises(RuntimeError, match="without credentials or query parameters"):
        mcp_tasks._api_url()

    monkeypatch.setenv("GROUNDED_MCP_API_URL", "https://api.example?token=secret")
    with pytest.raises(RuntimeError, match="without credentials or query parameters"):
        mcp_tasks._api_url()


def test_mcp_api_request_sends_bearer_to_configured_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setenv("GROUNDED_MCP_API_URL", "https://api.example")

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def read(self, _size: int) -> bytes:
            return b'{"status":"accepted"}'

    class Opener:
        def open(self, request: Any, *, timeout: float) -> Response:
            captured["url"] = request.full_url
            captured["authorization"] = request.get_header("Authorization")
            captured["timeout"] = timeout
            return Response()

    def build_opener(handler: Any) -> Opener:
        assert handler is mcp_tasks._RejectRedirects
        return Opener()

    monkeypatch.setattr(mcp_tasks, "build_opener", build_opener)

    result = mcp_tasks._api_request("caller-token", "GET", "/v1/batches")

    assert result == {"status": "accepted"}
    assert captured == {
        "url": "https://api.example/v1/batches",
        "authorization": "Bearer caller-token",
        "timeout": mcp_tasks._API_TIMEOUT_SECONDS,
    }


def test_mcp_task_result_marks_partial_batch_failure_and_retention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROUNDED_BATCH_RETENTION_DAYS", "2")
    result = mcp_tasks._task_from_batch(
        "a" * 32,
        {
            "status": "completed_with_errors",
            "total": 2,
            "succeeded": 1,
            "failed": 1,
            "pending": 0,
            "running": 0,
        },
        include_result=True,
    )

    assert result["status"] == "completed"
    assert result["ttlMs"] == 2 * 24 * 60 * 60 * 1000
    assert result["result"]["isError"] is True
    assert result["result"]["structuredContent"]["failed"] == 1
