"""Production entrypoint contracts; no model downloads, remote calls or mutable deployment."""
import json

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from grounded.api import app
from grounded.cli import app as cli_app
from grounded.entailment import EntailmentStage, LexicalConsistencyBackend, LEXICAL_THRESHOLDS, verify_with_entailment
from grounded.replay import replay_report
from grounded.verifier import verify

POLICY = "Unused items in their original packaging can be returned for a full refund within 30 days of delivery."
ANSWER = "You can return unused items within 60 days of delivery for a full refund."
REQUEST = {"answer": ANSWER, "policy_set": POLICY}


def test_opt_in_is_strict_same_across_cli_api_and_guardrail(tmp_path):
    with TestClient(app) as client:
        old = client.post("/v1/verify", json=REQUEST)
        explicit = client.post("/v1/verify", json={**REQUEST, "entailment_screen": False})
        assert old.status_code == explicit.status_code == 200
        assert old.json() == explicit.json() == verify(ANSWER, POLICY)
        assert old.json()["claims"][0]["verdict"] == "ABSTAIN"
        enabled = client.post("/v1/verify", json={**REQUEST, "entailment_screen": True})
        assert enabled.status_code == 200, enabled.text
        report = enabled.json()
        assert report["claims"][0]["verdict"] == "CONTRADICTED"
        assert report["provenance"]["degraded"] is True
        assert "/screen/" in report["provenance"]["models"]["entailment_stage"]
        inline = client.post("/v1/guardrail", json={**REQUEST, "mode": "inline", "entailment_screen": True})
        assert inline.status_code == 200
        assert inline.json()["report"] == report
        assert inline.json()["delivery"]["action"] == "handoff"
        assert inline.json()["delivery"]["reason"] == "verification_degraded"
        replayed = client.post("/v1/replay", json={"report": inline.json()["report"],
                                                    "request": {"answer": ANSWER, "policy": POLICY}})
        assert replayed.status_code == 200 and replayed.json()["matched"]
        assert client.post("/v1/verify", json={**REQUEST, "entailment_screen": "true"}).status_code == 422
    a, p = tmp_path / "answer.txt", tmp_path / "policy.txt"
    a.write_text(ANSWER, encoding="utf-8")
    p.write_text(POLICY, encoding="utf-8")
    result = CliRunner().invoke(cli_app, ["check", "--answer", str(a), "--policy", str(p), "--entailment-screen"])
    assert json.loads(result.stdout) == report
    assert replay_report(report, {"answer": ANSWER, "policy": POLICY})["matched"]
    assert not replay_report(report, {"answer": ANSWER + " Extra.", "policy": POLICY})["matched"]


def test_decide_report_explicitly_unavailable_for_runtime_replay():
    stage = EntailmentStage(LexicalConsistencyBackend(), LEXICAL_THRESHOLDS, emit_support=True)
    report = verify_with_entailment(ANSWER, POLICY, stage=stage)
    with pytest.raises(RuntimeError, match="entailment stage is unavailable"):
        replay_report(report, {"answer": ANSWER, "policy": POLICY})


def test_no_silent_fallback_when_screen_pair_budget_is_exceeded():
    answer = " ".join(f"Refunds are processed by clerk {n}." for n in range(25))
    policy = "\n\n".join(f"Gift cards cost {n} dollars." for n in range(25))
    assert verify(answer, policy)["claims"]
    with TestClient(app) as client:
        res = client.post("/v1/verify", json={"answer": answer, "policy_set": policy, "entailment_screen": True})
    assert res.status_code == 422 and "budget exceeded" in res.text
