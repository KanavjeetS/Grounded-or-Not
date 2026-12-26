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


def test_uploaded_jsonl_survives_queue_normalization_and_replays(tmp_path, monkeypatch):
    import asyncio

    from grounded import api, batch_jobs

    monkeypatch.setenv("GROUNDED_BATCH_STORE_DIR", str(tmp_path / "batch"))
    monkeypatch.setenv("GROUNDED_BATCH_WORKER_MODE", "external")
    for field in ("GROUNDED_BATCH_DATABASE_URL", "GROUNDED_BATCH_WORKER_DATABASE_URL"):
        monkeypatch.delenv(field, raising=False)
    rows = [REQUEST, {**REQUEST, "entailment_screen": True}, {**REQUEST, "use_tier_a_decomposer": None}]

    def upload(client, rows):
        return client.post("/v1/batches", files={"file": ("data.jsonl", "\n".join(json.dumps(r) for r in rows),
                                                          "application/x-ndjson")})

    oversized = {"answer": " ".join(f"Refunds are processed by clerk {n}." for n in range(25)),
                 "policy_set": "\n\n".join(f"Gift cards cost {n} dollars." for n in range(25)),
                 "entailment_screen": True}
    with TestClient(app) as client:
        res = upload(client, [*rows, oversized])
        assert res.status_code == 202, res.text
        batch_id = res.json()["batch_id"]
        assert upload(client, [{**REQUEST, "conversation": None}]).status_code == 422
        for _ in range(len(rows) + 1):
            claim = batch_jobs.claim_queued_batch("test-worker")
            assert claim == (batch_id, "local")
            asyncio.run(api._run_verification_batch(*claim, worker_id="test-worker", already_claimed=True))
        summary = client.get(f"/v1/batches/{batch_id}").json()
        assert (summary["succeeded"], summary["failed"]) == (3, 1)
        items = client.get(f"/v1/batches/{batch_id}/items").json()["items"]
        assert items[-1]["error_code"] == "request_rejected_422"
        for row, item in zip(rows, items[:-1], strict=True):
            assert item["error_code"] is None
            assert item["report"] == client.post("/v1/verify", json=row).json()
            assert replay_report(item["report"], {"answer": ANSWER, "policy": POLICY})["matched"]


def test_pre_upgrade_serialized_job_is_still_readable():
    from grounded.api import _verify_batch_item

    legacy = {**REQUEST, "question": "", "conversation": None, "customer_context": None, "bot_context": None,
              "as_of": None, "mode": None, "use_tier_a_decomposer": None}
    assert _verify_batch_item(json.dumps(legacy)) == verify(ANSWER, POLICY)

def test_legacy_batch_identity_is_stable_for_absent_and_disabled_modes():
    from grounded.api import _batch_identity_payload
    from grounded.contracts import GroundedVerificationRequest

    legacy = {"answer": ANSWER, "policy_set": POLICY, "question": "", "conversation": None,
              "customer_context": None, "bot_context": None, "as_of": None, "mode": None,
              "use_tier_a_decomposer": None}
    old_bytes = json.dumps(legacy, separators=(",", ":"), ensure_ascii=False)
    for payload in (REQUEST, {**REQUEST, "entailment_screen": False}):
        assert _batch_identity_payload(GroundedVerificationRequest(**payload)) == old_bytes
    assert _batch_identity_payload(GroundedVerificationRequest(**REQUEST, entailment_screen=True)) != old_bytes

@pytest.mark.parametrize("claim,policy", [
    ("माल वापस कर सकते हैं।", "माल वापस किया जा सकता है।"),
    ("Refunds are allowed.", "Refunds are allowed after revisión."),
    ("Delivery costs 20 euros.", "Delivery costs 10 euros.\n\n返金は可能です。"),
    ("Cafe\u0301 refunds are available.", "Cafe refunds are available."),
])
def test_screen_abstains_if_any_evidence_or_claim_contains_unrepresentable_letters(claim, policy):
    from grounded.entailment import lexical_screen_stage
    old = verify_with_entailment(claim, policy, stage=lexical_screen_stage(legacy=True))
    new = verify(claim, policy, entailment_screen=True)
    assert new["provenance"]["models"]["entailment_stage"] != old["provenance"]["models"]["entailment_stage"]
    decisions = [c for c in new["claims"] if c.get("rule_trace", {}).get("reason") == "unsupported_lexical_text"]
    assert decisions and all(c["verdict"] == "ABSTAIN" for c in decisions)
    assert not any(c["verdict"] == "UNSUPPORTED" for c in new["claims"])
    for report in (old, new):
        assert replay_report(report, {"policy": policy, "answer": claim})["matched"]
