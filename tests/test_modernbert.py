import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from grounded.cli import app
from grounded.modernbert import ModernBertScorer, benchmark_nli


class FakeScorer:
    def score(self, evidence, claim):
        return {"entailment": 0.8, "neutral": 0.1, "contradiction": 0.1}


def test_nli_benchmark_reports_confusion_without_input_text():
    cases = [{"id": "one", "evidence": "private evidence", "claim": "a claim", "expected": "entailment"},
             {"id": "two", "evidence": "private evidence", "claim": "a claim", "expected": "contradiction"}]
    result = benchmark_nli(cases, FakeScorer())
    assert result["accuracy"] == 0.5
    assert result["confusion"]["contradiction"]["entailment"] == 1
    assert result["decision_status"] == "uncalibrated_benchmark_only"
    assert "private evidence" not in json.dumps(result)
    with pytest.raises(ValueError, match="unique"):
        benchmark_nli(cases + cases[:1], FakeScorer())


def test_nli_rejects_invalid_probabilities():
    class Broken:
        def score(self, evidence, claim):
            return {"entailment": 1.0, "neutral": 1.0, "contradiction": 0.0}

    case = {"id": "one", "evidence": "text", "claim": "claim", "expected": "entailment"}
    with pytest.raises(ValueError, match="probabilities"):
        benchmark_nli([case], Broken())


def test_nli_rejects_overlong_inputs_before_inference():
    class Tokens:
        shape = (1, 2049)

    scorer = ModernBertScorer.__new__(ModernBertScorer)
    scorer.tokenizer = lambda *args, **kwargs: {"input_ids": Tokens()}
    with pytest.raises(ValueError, match="no truncation"):
        scorer.score("evidence", "claim")


def test_nli_cli_uses_shared_benchmark(tmp_path, monkeypatch):
    monkeypatch.setattr("grounded.cli.ModernBertScorer", lambda directory: FakeScorer())
    suite = Path(__file__).resolve().parents[1] / "eval/suites/nli-synthetic.yaml"
    result = CliRunner().invoke(app, ["benchmark-nli", str(suite), "--model-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["evaluated"] == len(yaml.safe_load(suite.read_text(encoding="utf-8"))["cases"])
    assert len(data["suite_sha256"]) == 64
