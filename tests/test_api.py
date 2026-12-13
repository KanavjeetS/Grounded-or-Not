import asyncio
import logging
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pathlib import Path
import json
import pytest

from grounded import api as grounded_api
from grounded.api import app
from grounded.verifier import verify
from grounded.evidence import close_evidence
from grounded.policy import compile_text_policies, validate_draft_snapshot
from grounded.evaluation import evaluate_suite
from grounded.retrieval import build_index, search_index
from grounded.runtime_health import runtime_health
from grounded.request_limits import RequestBodyLimitMiddleware, configured_max_request_bytes
import yaml


def test_batch_worker_logs_storage_error_type_without_exception_text(monkeypatch, caplog):
    secret_text = "customer@example.com"

    def fail_to_start(batch_id: str, tenant_id: str, *, worker_id: str) -> bool:
        raise grounded_api.batch_jobs.BatchStoreError(secret_text)

    monkeypatch.setattr(grounded_api.batch_jobs, "start_batch", fail_to_start)
    with caplog.at_level(logging.ERROR, logger="grounded.api"):
        asyncio.run(grounded_api._run_verification_batch("a" * 32, "tenant-a"))

    assert "BatchStoreError" in caplog.text
    assert secret_text not in caplog.text


def test_batch_startup_accepts_postgres_storage_for_webhooks(monkeypatch):
    async def idle_loop() -> None:
        await asyncio.Event().wait()

    async def recover_and_stop() -> None:
        await grounded_api._recover_verification_batches()
        await grounded_api._stop_verification_batches()

    monkeypatch.delenv("GROUNDED_BATCH_STORE_DIR", raising=False)
    monkeypatch.setenv("GROUNDED_BATCH_DATABASE_URL", "postgresql://runtime@example.invalid/db")
    monkeypatch.setattr(grounded_api.batch_webhooks, "load_targets", lambda: {"tenant-a": object()})
    monkeypatch.setattr(grounded_api.batch_jobs, "set_webhook_tenants", lambda _: None)
    monkeypatch.setattr(grounded_api.batch_jobs, "recover_pending_batches", lambda: [])
    monkeypatch.setattr(grounded_api, "_batch_webhook_loop", idle_loop)
    monkeypatch.setattr(grounded_api, "_batch_retention_loop", idle_loop)
    monkeypatch.setattr(grounded_api, "_BATCH_WEBHOOK_TASK", None)
    monkeypatch.setattr(grounded_api, "_BATCH_RETENTION_TASK", None)

    asyncio.run(recover_and_stop())


def test_external_batch_mode_leaves_execution_to_worker_process(monkeypatch):
    monkeypatch.setenv("GROUNDED_BATCH_WORKER_MODE", "external")
    before = set(grounded_api._BATCH_TASKS)

    grounded_api._schedule_batch("a" * 32, "tenant-a")

    assert grounded_api._BATCH_TASKS == before


def test_batch_recovery_loop_schedules_recovered_jobs(monkeypatch):
    batch_id = "a" * 32
    scheduled: list[tuple[str, str]] = []

    async def stop_after_recovery_interval(seconds: float) -> None:
        assert seconds == 15
        if scheduled:
            raise asyncio.CancelledError

    monkeypatch.setattr(grounded_api.asyncio, "sleep", stop_after_recovery_interval)
    monkeypatch.setattr(
        grounded_api.batch_jobs, "recover_pending_batches", lambda: [(batch_id, "tenant-a")],
    )
    monkeypatch.setattr(grounded_api, "_schedule_batch", lambda batch, tenant: scheduled.append((batch, tenant)))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(grounded_api._batch_recovery_loop())

    assert scheduled == [(batch_id, "tenant-a")]


def test_api_uses_same_core_and_validates_input():
    client = TestClient(app)
    payload = {"policy_set": "Policy text", "answer": "Answer text", "question": "Question"}
    response = client.post("/v1/verify", json=payload)
    assert response.status_code == 200
    assert response.json() == verify(payload["answer"], payload["policy_set"], payload["question"])
    assert client.post("/v1/verify", json={**payload, "policy_set": " "}).status_code == 422
    assert client.post("/v1/verify", json={**payload, "unknown_field": "ignored?"}).status_code == 422
    extended = {**payload, "customer_context": {"plan": "premium"}, "conversation": [{"role": "user", "content": "Hi"}]}
    assert client.post("/v1/verify", json=extended).json() == verify(
        payload["answer"], payload["policy_set"], payload["question"],
        customer_context=extended["customer_context"], conversation=extended["conversation"])
    document_set = {**payload, "policy_set": [{"name": "Refunds", "text": "Policy text"}]}
    response = client.post("/v1/verify", json=document_set)
    assert response.status_code == 200
    assert response.json() == verify("Answer text", "## Refunds\nPolicy text", "Question")
    assert client.post("/v1/verify", json={**payload, "as_of": "2026-12-08T12:00:00Z"}).status_code == 501
    assert client.post("/v1/verify", json={**payload, "mode": "inline"}).status_code == 501
    assert client.post("/v1/verify", json={**payload, "bot_context": ["Retrieved text"]}).status_code == 501


def test_policy_compile_api_passes_ocr_language_and_rejects_bad_tags(monkeypatch):
    captured = {}

    def capture_compile(directory, **kwargs):
        captured.update(kwargs)
        return {"status": "draft"}

    monkeypatch.setattr(grounded_api, "compile_text_policies", capture_compile)
    client = TestClient(app)
    response = client.post(
        "/v1/policy/compile",
        data={"pdf_parser": "docling", "pdf_ocr_language": "iso:fr"},
        files=[("files", ("policy.txt", b"Policy text.", "text/plain"))],
    )

    assert response.status_code == 200
    assert captured["pdf_ocr_language"] == "iso:fr"
    assert captured["pdf_parser"] == "docling"
    invalid = client.post(
        "/v1/policy/compile",
        data={"pdf_ocr_language": "english"},
        files=[("files", ("policy.txt", b"Policy text.", "text/plain"))],
    )
    assert invalid.status_code == 422


def test_policy_upload_snapshot_has_valid_source_provenance():
    response = TestClient(app).post(
        "/v1/policy/compile",
        files=[("files", ("return-policy.txt", b"Refunds are available within 14 days.", "text/plain"))],
    )

    assert response.status_code == 200, response.text
    snapshot = response.json()["snapshot"]
    assert snapshot["source_connector"]["type"] == "dashboard_upload"
    assert validate_draft_snapshot(snapshot) == snapshot


@pytest.mark.parametrize("body", [
    '{"policy_set":"Policy text","answer":"safe","answer":"unsafe"}',
    '{"policy_set":"Policy text","answer":"safe","customer_context":{"plan":"basic","plan":"premium"}}',
    '{"policy_set":"Policy text","answer":"safe","customer_context":{"score":NaN}}',
])
def test_api_rejects_ambiguous_or_nonstandard_json_request_bodies(body):
    response = TestClient(app).post("/v1/verify", content=body, headers={"content-type": "application/json"})

    assert response.status_code == 422
    assert "Invalid JSON request body" in response.json()["detail"]


def test_api_rejects_request_bodies_above_configured_limit(monkeypatch):
    limited_app = FastAPI()
    limited_app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=32)

    @limited_app.post("/echo")
    def echo(payload: dict[str, str]) -> dict[str, str]:
        return payload

    client = TestClient(limited_app)
    assert client.post("/echo", json={"ok": "yes"}).status_code == 200
    oversized = client.post("/echo", content=b'{"payload":"' + b"x" * 64 + b'"}',
                            headers={"content-type": "application/json"})
    assert oversized.status_code == 413
    assert "32-byte limit" in oversized.json()["detail"]

    monkeypatch.delenv("GROUNDED_MAX_REQUEST_BYTES", raising=False)
    assert configured_max_request_bytes() == 16 * 1024 * 1024
    monkeypatch.setenv("GROUNDED_MAX_REQUEST_BYTES", "1024")
    assert configured_max_request_bytes() == 1024
    monkeypatch.setenv("GROUNDED_MAX_REQUEST_BYTES", "0")
    with pytest.raises(RuntimeError, match="positive integer"):
        configured_max_request_bytes()


def test_api_rejects_oversized_streamed_body_without_content_length():
    import asyncio

    messages = [
        {"type": "http.request", "body": b"1234", "more_body": True},
        {"type": "http.request", "body": b"5678", "more_body": False},
    ]
    sent = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    async def consumes_body(scope, next_receive, next_send):
        while (await next_receive())["more_body"]:
            pass

    middleware = RequestBodyLimitMiddleware(consumes_body, max_body_bytes=6)
    scope = {"type": "http", "method": "POST", "path": "/stream", "headers": []}
    asyncio.run(middleware(scope, receive, send))

    assert sent[0]["status"] == 413
    assert b"6-byte limit" in sent[1]["body"]


def test_evidence_api_uses_shared_closure_and_checks_integrity():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    client = TestClient(app)
    payload = {"snapshot": snapshot, "rules": rules, "action": "receive_refund"}
    response = client.post("/v1/evidence", json=payload)
    assert response.status_code == 200
    assert response.json() == close_evidence(snapshot, rules, [], "receive_refund")
    snapshot["documents"][0]["text"] = "modified"
    assert client.post("/v1/evidence", json=payload).status_code == 422


def test_evaluation_api_uses_shared_harness():
    suite = (Path(__file__).resolve().parents[1] / "eval/suites/refunds-canonical.yaml").read_text(encoding="utf-8")
    client = TestClient(app)
    response = client.post("/v1/eval", json={"suite": suite})
    assert response.status_code == 200
    assert response.json() == evaluate_suite(yaml.safe_load(suite))
    assert client.post("/v1/eval", json={"suite": "name: test"}).status_code == 422


def test_search_api_uses_shared_index(tmp_path):
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    index = tmp_path / "index"
    build_index(snapshot, index)
    payload = {"snapshot": snapshot, "index_path": str(index), "query": "unused", "rules": rules}
    client = TestClient(app)
    response = client.post("/v1/search", json=payload)
    assert response.status_code == 200
    assert response.json() == search_index(snapshot, index, "unused", rule_set=rules)
    assert client.post("/v1/search", json={**payload, "index_path": str(tmp_path / 'missing')}).status_code == 422


def test_search_api_uses_sqlite_index_for_dashboard_local_search(tmp_path):
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    index = tmp_path / "sqlite-index"
    build_index(snapshot, index, "sqlite")
    payload = {"snapshot": snapshot, "index_path": str(index), "query": "unused", "rules": rules}

    response = TestClient(app).post("/v1/search", json=payload)

    assert response.status_code == 200
    assert response.json()["retrieval"] == "sqlite-fts5-bm25"
    assert response.json() == search_index(snapshot, index, "unused", rule_set=rules)
def test_health_endpoints_disclose_runtime_and_verifier_readiness():
    client = TestClient(app)

    live = client.get("/health/live")
    ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "alive", "service": "grounded-local-api"}
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["production_ready"] is False
    assert body["verification"]["automatic_verdicts"] is False
    assert body["checks"] == {"request": {"status": "ready"}, "report": {"status": "ready"}}
    assert body == runtime_health()
