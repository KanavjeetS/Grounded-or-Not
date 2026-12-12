import json
from hashlib import sha256
from pathlib import Path
import secrets
import subprocess
import sys
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.active_policy import verify_active_publication
from grounded.api import guardrail_active_policy
from grounded.cli import app as cli_app
from grounded.contracts import ActiveGuardrailResponse
from grounded.request_auth import APIKeyAuthMiddleware


def test_synthetic_active_policy_demo_generates_only_public_signers_and_verifies(
    tmp_path: Path, monkeypatch,
) -> None:
    demo = tmp_path / "synthetic-demo"
    subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" /
                             "create_synthetic_active_policy_demo.py"), "--out", str(demo)],
        cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True, text=True,
    )
    keyring = json.loads((demo / "keyring.json").read_text(encoding="utf-8"))
    answer = (demo / "answer.txt").read_text(encoding="utf-8")
    context = json.loads((demo / "context.json").read_text(encoding="utf-8"))

    result = verify_active_publication(
        demo / "policy-store" / "synthetic-tenant", keyring, answer, customer_context=context,
    )

    assert result["policy_coverage"]["policy_coverage_verified"] is True
    assert result["report"]["answer_verdict"] == "POLICY_VIOLATION"
    assert result["report"]["claims"][0]["verdict"] == "CONTRADICTED"
    assert {"answer.txt", "context.json", "keyring.json", "publication.json", "policy-store"} <= {
        path.name for path in demo.iterdir()
    }
    assert not any("private" in path.name.lower() for path in demo.rglob("*"))

    second_attempt = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" /
                             "create_synthetic_active_policy_demo.py"), "--out", str(demo)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
    )
    assert second_attempt.returncode == 2
    assert "exists" in second_attempt.stderr.lower()

    token = secrets.token_urlsafe(36)
    token_keys = tmp_path / "tenant-api-keys.json"
    token_keys.write_text(json.dumps({
        "schema_version": "1",
        "keys": [{
            "key_id": "demo-verification", "tenant_id": "synthetic-tenant",
            "token_sha256": sha256(token.encode("ascii")).hexdigest(),
            "scopes": ["policy:read", "verification:run"],
        }],
    }), encoding="utf-8")
    monkeypatch.setenv("GROUNDED_API_TENANT_KEYS_FILE", str(token_keys))
    monkeypatch.setenv("GROUNDED_POLICY_KEYRINGS_DIR", str(demo / "tenant-keyrings"))
    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(demo / "policy-store"))
    for variable in ("GROUNDED_API_KEY", "GROUNDED_API_KEY_FILE", "GROUNDED_OIDC_ISSUER",
                     "GROUNDED_OIDC_AUDIENCE", "GROUNDED_OIDC_JWKS_URL"):
        monkeypatch.delenv(variable, raising=False)
    resolved_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    cli_result = CliRunner().invoke(cli_app, [
        "check", "--answer", str(demo / "answer.txt"), "--context", str(demo / "context.json"),
        "--active-policy-store", str(demo / "policy-store" / "synthetic-tenant"),
        "--keyring", str(demo / "keyring.json"), "--resolved-at", resolved_at,
    ])
    assert cli_result.exit_code == 30, cli_result.output
    cli_report = json.loads(cli_result.output)["report"]
    test_api = FastAPI()
    test_api.add_middleware(APIKeyAuthMiddleware)
    test_api.add_api_route(
        "/v1/guardrail/active", guardrail_active_policy, methods=["POST"],
        response_model=ActiveGuardrailResponse, response_model_exclude_unset=True,
    )
    with TestClient(test_api) as client:
        response = client.post(
            "/v1/guardrail/active", headers={"Authorization": f"Bearer {token}"},
            json={"answer": answer, "customer_context": context, "resolved_at": resolved_at},
        )
    assert response.status_code == 200, response.text
    assert response.json()["policy_coverage"]["policy_coverage_verified"] is True
    assert response.json()["report"]["answer_verdict"] == "POLICY_VIOLATION"
    assert response.json()["report"]["claims"][0]["verdict"] == "CONTRADICTED"
    assert response.json()["delivery"]["action"] == "handoff"
    assert response.json()["report"]["provenance"]["report_hash"] == cli_report["provenance"]["report_hash"]
