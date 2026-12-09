from hashlib import sha256
import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from grounded.cli import app
from grounded.factcg import FactCGScorer, artifact_manifest_sha256, benchmark_cases, validate_artifacts


def test_artifact_integrity_and_missing_files(tmp_path):
    file = tmp_path / "model.bin"
    file.write_bytes(b"model")
    hashes = {"model.bin": sha256(b"model").hexdigest()}
    validate_artifacts(tmp_path, hashes)
    file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        validate_artifacts(tmp_path, hashes)
    file.unlink()
    with pytest.raises(ValueError, match="Missing"):
        validate_artifacts(tmp_path, hashes)


def test_artifact_manifest_fingerprint_is_order_independent_and_content_sensitive():
    expected = {"config.json": "a" * 64, "model.safetensors": "b" * 64}
    reordered = {"model.safetensors": "b" * 64, "config.json": "a" * 64}
    changed = {"config.json": "a" * 64, "model.safetensors": "c" * 64}

    assert artifact_manifest_sha256(expected) == artifact_manifest_sha256(reordered)
    assert artifact_manifest_sha256(expected) != artifact_manifest_sha256(changed)
    assert len(artifact_manifest_sha256(expected)) == 64


def test_benchmark_reports_raw_scores_without_inputs():
    class Scorer:
        def score(self, evidence, claim):
            return 0.75 if claim == "supported" else 0.25

    cases = [{"id": "one", "evidence": "private", "claim": "supported", "supported": True},
             {"id": "two", "evidence": "private", "claim": "other", "supported": False}]
    result = benchmark_cases(cases, Scorer())
    assert result["accuracy"] == 1 and result["evaluated"] == 2
    assert result["threshold_status"] == "uncalibrated_benchmark_only"
    assert "private" not in json.dumps(result)
    with pytest.raises(ValueError, match="unique"):
        benchmark_cases(cases + cases[:1], Scorer())


def test_cli_benchmark_routes_through_shared_scorer(tmp_path, monkeypatch):
    class Scorer:
        def __init__(self, directory):
            assert directory == tmp_path

        def score(self, evidence, claim):
            return 0.75

    monkeypatch.setattr("grounded.cli.FactCGScorer", Scorer)
    suite = Path(__file__).resolve().parents[1] / "eval/suites/factcg-synthetic.yaml"
    result = CliRunner().invoke(app, ["benchmark-factcg", str(suite), "--model-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["evaluated"] == len(yaml.safe_load(suite.read_text(encoding="utf-8"))["cases"])
    assert data["threshold_status"] == "uncalibrated_benchmark_only"
    assert len(data["suite_sha256"]) == 64


def test_long_inputs_are_rejected_before_model_inference():
    class Tokens:
        shape = (1, 513)

    scorer = FactCGScorer.__new__(FactCGScorer)
    scorer.tokenizer = lambda *args, **kwargs: {"input_ids": Tokens()}
    with pytest.raises(ValueError, match="no truncation"):
        scorer.score("long evidence", "claim")
