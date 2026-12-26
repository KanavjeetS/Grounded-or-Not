"""Optional local model capability; default suite does not install or invoke ML weights."""
import json
import os
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from grounded import runtime_nli
from grounded.api import app
from grounded.cli import app as cli_app
from grounded.replay import replay_report
from grounded.verifier import verify

ANSWER = "The library opens on Monday."
POLICY = "The library is closed on Monday."
PAYLOAD = {"answer": ANSWER, "policy_set": POLICY, "entailment_model_screen": True}
MODEL_SETUP = ("GROUNDED_NLI_SCREEN_PYTHON", "GROUNDED_NLI_SCREEN_MODELS", "GROUNDED_NLI_SCREEN_LOCK")


def test_unconfigured_model_stays_degraded_without_lexical_fallback(monkeypatch):
    for key in MODEL_SETUP:
        monkeypatch.delenv(key, raising=False)
    with TestClient(app) as client:
        result = client.post("/v1/guardrail", json={**PAYLOAD, "mode": "inline"})
        assert result.status_code == 200
        body = result.json()
        assert body["report"]["claims"][0]["verdict"] == "ABSTAIN"
        assert body["report"]["provenance"]["degraded"] is True
        assert "unavailable" in body["report"]["provenance"]["models"]["entailment_stage"]
        assert body["delivery"]["action"] == "handoff"
        assert client.post("/v1/verify", json={**PAYLOAD, "entailment_screen": True}).status_code == 422
        assert client.post("/v1/verify", json={**PAYLOAD, "entailment_model_screen": "true"}).status_code == 422
        rejected = client.post("/v1/replay", json={"report": body["report"],
                                                "request": {"answer": ANSWER, "policy": POLICY}})
        assert rejected.status_code == 409


def test_model_screen_does_not_emit_support(monkeypatch, tmp_path):
    called = []

    def synthetic_score(pairs):
        called.extend(pairs)
        return runtime_nli.PROFILE + "/fixture", {
            pair: {"entailment": .999, "contradiction": .0005, "neutral": .0005} for pair in pairs}

    monkeypatch.setattr(runtime_nli, "_infer", synthetic_score)
    report = verify(ANSWER, POLICY, entailment_model_screen=True)
    assert called == [(POLICY, ANSWER)]
    assert report["claims"][0]["verdict"] == "ABSTAIN"
    assert report["provenance"]["degraded"] is True
    assert replay_report(report, {"answer": ANSWER, "policy": POLICY})["matched"]
    p, a = tmp_path / "p.txt", tmp_path / "a.txt"
    p.write_text(POLICY, encoding="utf-8")
    a.write_text(ANSWER, encoding="utf-8")
    r = CliRunner().invoke(cli_app, ["check", "--answer", str(a), "--policy", str(p), "--entailment-model-screen"])
    assert r.exit_code == 30  # NEEDS_REVIEW
    assert json.loads(r.stdout) == report


def test_bounded_or_unreadable_pairs_do_not_call_worker(monkeypatch):
    def unexpected(_):
        pytest.fail("overbudget or unreadable inputs must not call the model")
    monkeypatch.setattr(runtime_nli, "_infer", unexpected)
    for answer, policy in [
        (ANSWER, "\n\n".join(f"The library is closed on weekday {i}." for i in range(5))),
        ("पुस्तकालय बंद है।", "पुस्तकालय खुला है।"),
    ]:
        result = verify(answer, policy, entailment_model_screen=True)
        assert result["claims"][0]["verdict"] == "ABSTAIN"
        assert result["provenance"]["degraded"]


@pytest.mark.skipif(sys.platform != "linux", reason="Optional model worker runs only on Linux.")
def test_saturation_never_runs_second_worker(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("saturated worker called a subprocess")
    monkeypatch.setattr(runtime_nli.subprocess, "run", unexpected)
    assert runtime_nli.ADMISSION.acquire(blocking=False)
    try:
        result = verify(ANSWER, POLICY, entailment_model_screen=True)
        assert result["claims"][0]["verdict"] == "ABSTAIN"
    finally:
        runtime_nli.ADMISSION.release()


@pytest.mark.skipif(not all(os.environ.get(k) for k in MODEL_SETUP),
                    reason="Pinned local model runtime is not explicitly configured.")
def test_real_pinned_cpu_worker_api_and_replay():
    # Caller provides a disposable local lock and already hash-pinned artifact directory.
    assert Path(os.environ["GROUNDED_NLI_SCREEN_MODELS"]).is_dir()
    with TestClient(app) as client:
        result = client.post("/v1/guardrail", json={**PAYLOAD, "mode": "inline"})
        assert result.status_code == 200
        body = result.json()
        report = body["report"]
        assert report["claims"][0]["verdict"] == "CONTRADICTED"
        assert body["delivery"]["action"] == "handoff"
        assert "/unavailable/" not in report["provenance"]["models"]["entailment_stage"]
        reply = client.post("/v1/replay", json={"report": report, "request": {"answer": ANSWER, "policy": POLICY}})
        assert reply.status_code == 200 and reply.json()["matched"]


@pytest.mark.skipif(sys.platform != "linux", reason="Admission file lock is Linux-only.")
def test_shared_lock_contention_timeout_and_replay_are_fail_closed(tmp_path, monkeypatch):
    import fcntl
    import subprocess

    lock = tmp_path / "model.lock"
    for key, val in zip(MODEL_SETUP, (sys.executable, str(tmp_path), str(lock)), strict=True):
        monkeypatch.setenv(key, val)
    calls = []

    def timeout(*args, **kwargs):
        calls.append(kwargs)
        raise subprocess.TimeoutExpired(args[0], timeout=kwargs["timeout"])

    monkeypatch.setattr(runtime_nli.subprocess, "run", timeout)
    with lock.open("a+b") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = verify(ANSWER, POLICY, entailment_model_screen=True)
        assert report["claims"][0]["verdict"] == "ABSTAIN"
        assert not calls
    report = verify(ANSWER, POLICY, entailment_model_screen=True)
    assert report["claims"][0]["verdict"] == "ABSTAIN"
    assert len(calls) == 1 and calls[0]["timeout"] == 60
    assert calls[0]["env"]["HF_HUB_OFFLINE"] == "1"
    assert calls[0]["env"]["TRANSFORMERS_OFFLINE"] == "1"
    with pytest.raises(RuntimeError, match="unavailable"):
        replay_report(report, {"answer": ANSWER, "policy": POLICY})
