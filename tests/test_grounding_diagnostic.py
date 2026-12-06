from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from threading import Lock
import time

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app
from grounded.cli import app as cli
from grounded.grounding_diagnostic import LocalGroundingService, ModelUnavailable, score_support


class FakeScorer:
    def score(self, evidence, claim):
        return 0.4938


def test_raw_score_is_not_a_verdict():
    result = score_support(FakeScorer(), "Some evidence", "Some claim")
    assert result["score"] == 0.4938
    assert result["score_type"] == "uncalibrated_support"
    assert result["verdict"] is None and result["calibrated"] is False
    assert "Some evidence" not in json.dumps(result)
    with pytest.raises(ValueError, match="nonempty"):
        score_support(FakeScorer(), " ", "Claim")


def test_service_loads_once_and_serializes_concurrent_requests(tmp_path):
    state = {"loads": 0, "active": 0, "peak": 0}
    lock = Lock()

    class Instrumented:
        def __init__(self, directory):
            assert directory == tmp_path
            state["loads"] += 1

        def score(self, evidence, claim):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.01)
            with lock:
                state["active"] -= 1
            return 0.5

    service = LocalGroundingService(str(tmp_path), Instrumented)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: service.score("Evidence", "Claim"), range(8)))
    assert state["loads"] == 1 and state["peak"] == 1
    assert all(result["score"] == 0.5 for result in results)


def test_disabled_or_unavailable_model_returns_clear_service_error(tmp_path):
    with pytest.raises(ModelUnavailable, match="disabled"):
        LocalGroundingService(None).score("Evidence", "Claim")

    def broken(directory):
        raise ValueError(f"Secret path {directory}")

    with pytest.raises(ModelUnavailable, match="Unable to load") as error:
        LocalGroundingService(str(tmp_path), broken).score("Evidence", "Claim")
    assert str(tmp_path) not in str(error.value)


def test_cli_and_api_use_same_score_contract(tmp_path, monkeypatch):
    service = LocalGroundingService(str(tmp_path), lambda directory: FakeScorer())
    monkeypatch.setattr("grounded.api.grounding_service", service)
    monkeypatch.setattr("grounded.cli.FactCGScorer", lambda directory: FakeScorer())
    payload = {"evidence": "Policy evidence", "claim": "Claim text"}
    client = TestClient(app)
    response = client.post("/v1/grounding-diagnostic", json=payload)
    assert response.status_code == 200
    paths = []
    for key in ("evidence", "claim"):
        path = tmp_path / f"{key}.txt"
        path.write_text(payload[key], encoding="utf-8")
        paths.append(path)
    result = CliRunner().invoke(cli, ["score-support", "--evidence", str(paths[0]), "--claim", str(paths[1]), "--model-dir", str(tmp_path)])
    assert result.exit_code == 0 and json.loads(result.stdout) == response.json()
    assert client.post("/v1/grounding-diagnostic", json={**payload, "model_dir": "arbitrary"}).status_code == 422
    assert client.post("/v1/grounding-diagnostic", json={**payload, "claim": " "}).status_code == 422
    monkeypatch.setattr("grounded.api.grounding_service", LocalGroundingService(None))
    assert client.post("/v1/grounding-diagnostic", json=payload).status_code == 503
