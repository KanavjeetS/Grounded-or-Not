import json

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app
from grounded.cli import app as cli
from grounded.ensemble_diagnostic import LocalNliService
from grounded.grounding_diagnostic import LocalGroundingService
from grounded.model_review import review_with_models
from grounded.replay import replay_report, report_hash
from grounded.verifier import verify


class Support:
    def fits(self, evidence, claim):
        return True

    def score(self, evidence, claim):
        return 0.2


class Nli:
    def score(self, evidence, claim):
        return {"entailment": 0.1, "neutral": 0.2, "contradiction": 0.7}


def services(tmp_path):
    return LocalGroundingService(str(tmp_path), lambda _: Support()), LocalNliService(str(tmp_path), lambda _: Nli())


def test_observations_are_separate_from_replayable_review_report(tmp_path):
    support, nli = services(tmp_path)
    request = {"answer": "Refunds are available. Requests need a photo.", "policy": "Policy text.", "question": "Question?"}
    result = review_with_models(**request, grounding_service=support, nli_service=nli)
    assert result["report"] == verify(**request)
    assert result["report"]["provenance"]["report_hash"] == report_hash(result["report"])
    assert replay_report(result["report"], request)["matched"] is True
    assert result["report"]["answer_verdict"] == "NEEDS_REVIEW"
    assert all(claim["verdict"] == "ABSTAIN" for claim in result["report"]["claims"])
    observations = result["model_analysis"]["observations"]
    assert result["model_analysis"]["status"] == "complete" and len(observations) == 2
    assert observations[0]["signals"]["support"]["score"] == 0.2
    assert observations[0]["signals"]["nli"]["scores"]["contradiction"] == 0.7


def test_model_failure_and_limit_are_explicit(tmp_path):
    support, nli = services(tmp_path)
    answer = " ".join(f"Statement {i}." for i in range(10))
    result = review_with_models(answer, "Policy", "", support, nli)
    observations = result["model_analysis"]["observations"]
    assert [item["status"] for item in observations] == ["scored"] * 8 + ["skipped"] * 2
    assert result["model_analysis"]["status"] == "partial"
    result = review_with_models("First statement. Second statement.", "Policy", "", support, LocalNliService(None))
    assert [item["status"] for item in result["model_analysis"]["observations"]] == ["unavailable", "skipped"]
    assert result["report"]["answer_verdict"] == "NEEDS_REVIEW"


def test_model_review_cli_api_share_core(tmp_path, monkeypatch):
    support, nli = services(tmp_path)
    monkeypatch.setattr("grounded.api.grounding_service", support)
    monkeypatch.setattr("grounded.api.nli_service", nli)
    monkeypatch.setattr("grounded.cli.LocalGroundingService", lambda _: services(tmp_path)[0])
    monkeypatch.setattr("grounded.cli.LocalNliService", lambda _: services(tmp_path)[1])
    request = {"answer": "Answer.", "policy": "Policy."}
    api_request = {"answer": request["answer"], "policy_set": request["policy"]}
    response = TestClient(app).post("/v1/model-review", json=api_request)
    assert response.status_code == 200
    paths = []
    for name in ("answer", "policy"):
        path = tmp_path / f"{name}.txt"
        path.write_bytes(request[name].encode("utf-8"))
        paths.append(path)
    result = CliRunner().invoke(cli, ["review-models", "--answer", str(paths[0]), "--policy", str(paths[1]),
                                      "--support-model", str(tmp_path), "--nli-model", str(tmp_path)])
    assert result.exit_code == 30 and json.loads(result.stdout) == response.json()


def test_model_review_cli_reports_unavailable_models_and_review_exit(tmp_path):
    paths = []
    for name, content in (("answer", "Refunds are available."), ("policy", "Refunds are not allowed.")):
        path = tmp_path / f"{name}.txt"
        path.write_text(content, encoding="utf-8")
        paths.append(path)
    support_model = tmp_path / "support-model"
    nli_model = tmp_path / "nli-model"
    support_model.mkdir()
    nli_model.mkdir()

    result = CliRunner().invoke(cli, ["review-models", "--answer", str(paths[0]), "--policy", str(paths[1]),
                                      "--support-model", str(support_model), "--nli-model", str(nli_model)])

    payload = json.loads(result.stdout)
    assert result.exit_code == 30
    assert payload["model_analysis"]["status"] == "partial"
    assert payload["model_analysis"]["observations"][0]["status"] == "unavailable"


def test_model_review_api_and_cli_reject_invalid_conversation_turns(tmp_path):
    answer = tmp_path / "answer.txt"
    policy = tmp_path / "policy.txt"
    conversation = tmp_path / "conversation.json"
    support_model = tmp_path / "support-model"
    nli_model = tmp_path / "nli-model"
    answer.write_text("An answer.", encoding="utf-8")
    policy.write_text("A policy.", encoding="utf-8")
    conversation.write_text(json.dumps([{"role": "tool", "content": "invalid role"}]), encoding="utf-8")
    support_model.mkdir()
    nli_model.mkdir()

    payload = {
        "answer": "An answer.",
        "policy_set": "A policy.",
        "conversation": [{"role": "tool", "content": "invalid role"}],
    }
    assert TestClient(app).post("/v1/model-review", json=payload).status_code == 422

    result = CliRunner().invoke(
        cli,
        ["review-models", "--answer", str(answer), "--policy", str(policy),
         "--support-model", str(support_model), "--nli-model", str(nli_model),
         "--conversation", str(conversation)],
    )

    assert result.exit_code == 2
    assert "Invalid verification request" in result.stderr
    assert "Traceback" not in result.stderr
