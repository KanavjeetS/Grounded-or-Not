from fastapi.testclient import TestClient
from pathlib import Path
import json

from grounded.api import app
from grounded.verifier import verify
from grounded.evidence import close_evidence
from grounded.policy import compile_text_policies
from grounded.evaluation import evaluate_suite
import yaml


def test_api_uses_same_core_and_validates_input():
    client = TestClient(app)
    payload = {"policy": "Policy text", "answer": "Answer text", "question": "Question"}
    response = client.post("/v1/verify", json=payload)
    assert response.status_code == 200
    assert response.json() == verify(payload["answer"], payload["policy"], payload["question"])
    assert client.post("/v1/verify", json={**payload, "policy": " "}).status_code == 422
    assert client.post("/v1/verify", json={**payload, "unknown_field": "ignored?"}).status_code == 422
    extended = {**payload, "customer_context": {"plan": "premium"}, "conversation": [{"role": "user", "content": "Hi"}]}
    assert client.post("/v1/verify", json=extended).json() == verify(
        payload["answer"], payload["policy"], payload["question"],
        customer_context=extended["customer_context"], conversation=extended["conversation"])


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
