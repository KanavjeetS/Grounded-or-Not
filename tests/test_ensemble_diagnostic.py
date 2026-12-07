from concurrent.futures import ThreadPoolExecutor
import json
from threading import Lock
import time

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app
from grounded.cli import app as cli
from grounded.ensemble_diagnostic import LocalNliService, diagnose_ensemble
from grounded.grounding_diagnostic import LocalGroundingService, ModelUnavailable


class FakeNli:
    def score(self, evidence, claim):
        return {"entailment": 0.1, "neutral": 0.2, "contradiction": 0.7}


class FakeSupport:
    def score(self, evidence, claim):
        return 0.25


def services(directory):
    return LocalGroundingService(str(directory), lambda _: FakeSupport()), LocalNliService(str(directory), lambda _: FakeNli())


def test_ensemble_returns_independent_uncalibrated_signals(tmp_path):
    support, nli = services(tmp_path)
    result = diagnose_ensemble(support, nli, "Policy evidence", "Customer claim")
    assert result["support"]["score"] == 0.25
    assert result["nli"]["scores"]["contradiction"] == 0.7
    assert result["verdict"] is None and result["calibrated"] is False
    assert "Policy evidence" not in json.dumps(result)
    with pytest.raises(ModelUnavailable, match="NLI is disabled"):
        diagnose_ensemble(support, LocalNliService(None), "Evidence", "Claim")


def test_nli_service_serializes_load_and_inference(tmp_path):
    state = {"loads": 0, "active": 0, "peak": 0}
    lock = Lock()

    class Instrumented(FakeNli):
        def __init__(self, directory):
            state["loads"] += 1

        def score(self, evidence, claim):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.01)
            with lock:
                state["active"] -= 1
            return super().score(evidence, claim)

    service = LocalNliService(str(tmp_path), Instrumented)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: service.score("evidence", "claim"), range(8)))
    assert state["loads"] == 1 and state["peak"] == 1
    assert all(result["scores"]["contradiction"] == 0.7 for result in results)


def test_invalid_nli_outputs_do_not_become_results(tmp_path):
    class Broken:
        def score(self, evidence, claim):
            return {"entailment": 0.9, "neutral": 0.9, "contradiction": 0.9}

    with pytest.raises(RuntimeError, match="invalid scores"):
        LocalNliService(str(tmp_path), lambda _: Broken()).score("Evidence", "Claim")


def test_ensemble_cli_api_parity_and_configuration(tmp_path, monkeypatch):
    support, nli = services(tmp_path)
    monkeypatch.setattr("grounded.api.grounding_service", support)
    monkeypatch.setattr("grounded.api.nli_service", nli)
    monkeypatch.setattr("grounded.cli.LocalGroundingService", lambda _: services(tmp_path)[0])
    monkeypatch.setattr("grounded.cli.LocalNliService", lambda _: services(tmp_path)[1])
    payload = {"evidence": "Evidence", "claim": "Claim"}
    response = TestClient(app).post("/v1/ensemble-diagnostic", json=payload)
    assert response.status_code == 200
    paths = []
    for key in ("evidence", "claim"):
        path = tmp_path / f"{key}.txt"
        path.write_bytes(payload[key].encode("utf-8"))
        paths.append(path)
    result = CliRunner().invoke(cli, ["score-ensemble", "--evidence", str(paths[0]), "--claim", str(paths[1]),
                                      "--support-model", str(tmp_path), "--nli-model", str(tmp_path)])
    assert result.exit_code == 0 and json.loads(result.stdout) == response.json()
    monkeypatch.setattr("grounded.api.nli_service", LocalNliService(None))
    assert TestClient(app).post("/v1/ensemble-diagnostic", json=payload).status_code == 503
    assert TestClient(app).post("/v1/ensemble-diagnostic", json={**payload, "model_dir": "bad"}).status_code == 422
