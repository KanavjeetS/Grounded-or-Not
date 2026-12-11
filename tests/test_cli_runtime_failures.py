from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from grounded import cli
from grounded.cli import app


def write_file(path: Path, content: str = "{}") -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def fail_runtime(*_args, **_kwargs):
    raise RuntimeError("simulated runtime failure")


def assert_runtime_exit(result, prefix: str) -> None:
    assert result.exit_code == 3
    assert prefix in result.stderr
    assert "simulated runtime failure" in result.stderr
    assert "Traceback" not in result.stderr


def test_review_snapshot_runtime_failure_exits_three(tmp_path, monkeypatch):
    snapshot = write_file(tmp_path / "snapshot.json")
    rules = write_file(tmp_path / "rules.json")
    answer = write_file(tmp_path / "answer.txt", "Refunds are available.")
    monkeypatch.setattr(cli, "read_draft_snapshot", lambda _path: {})
    monkeypatch.setattr(cli, "review_snapshot", fail_runtime)

    result = CliRunner().invoke(app, ["review-snapshot", "--snapshot", str(snapshot), "--rules", str(rules),
                                      "--answer", str(answer)])

    assert_runtime_exit(result, "Unable to review snapshot:")


def test_replay_runtime_failure_exits_three(tmp_path, monkeypatch):
    report = write_file(tmp_path / "report.json")
    request = write_file(tmp_path / "request.json")
    monkeypatch.setattr(cli, "replay_report", fail_runtime)

    result = CliRunner().invoke(app, ["replay", str(report), "--request", str(request)])

    assert_runtime_exit(result, "Unable to replay:")


def test_index_runtime_failure_exits_three(tmp_path, monkeypatch):
    snapshot = write_file(tmp_path / "snapshot.json")
    monkeypatch.setattr(cli, "read_draft_snapshot", lambda _path: {})
    monkeypatch.setattr(cli, "build_index", fail_runtime)

    result = CliRunner().invoke(app, ["index", str(snapshot), "--out", str(tmp_path / "index")])

    assert_runtime_exit(result, "Index runtime failed:")


def test_search_runtime_failure_exits_three(tmp_path, monkeypatch):
    snapshot = write_file(tmp_path / "snapshot.json")
    index = tmp_path / "index"
    index.mkdir()
    monkeypatch.setattr(cli, "read_draft_snapshot", lambda _path: {})
    monkeypatch.setattr(cli, "search_index", fail_runtime)

    result = CliRunner().invoke(app, ["search", "--snapshot", str(snapshot), "--index", str(index), "--query", "refund"])

    assert_runtime_exit(result, "Search runtime failed:")


def test_serve_runtime_failure_exits_three(monkeypatch):
    monkeypatch.setattr(cli, "_run_local_api", fail_runtime)

    result = CliRunner().invoke(app, ["serve", "--host", "127.0.0.1", "--port", "18092"])

    assert_runtime_exit(result, "Unable to start the local API:")


def test_serve_starts_the_api_on_the_requested_interface(monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=lambda *args, **kwargs: calls.append((args, kwargs))))

    result = CliRunner().invoke(app, ["serve", "--host", "127.0.0.1", "--port", "18092"])

    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    (api_app,), options = calls[0]
    assert api_app.title == "Grounded local development API"
    assert options == {"host": "127.0.0.1", "port": 18092, "log_level": "info"}


def test_serve_blocks_non_loopback_bind_without_api_key(monkeypatch):
    monkeypatch.delenv("GROUNDED_API_KEY", raising=False)
    monkeypatch.setattr(cli, "_run_local_api", lambda *_args: pytest.fail("unexpected server start"))
    result = CliRunner().invoke(app, ["serve", "--host", "0.0.0.0"])
    assert result.exit_code == 3
    assert "GROUNDED_API_KEY" in result.stderr
    assert "simulated runtime failure" not in result.stderr


def test_serve_allows_non_loopback_bind_when_key_is_configured(monkeypatch):
    key = "gnd_test_key_0123456789abcdefghijkl"
    monkeypatch.setenv("GROUNDED_API_KEY", key)
    calls = []
    monkeypatch.setattr(cli, "_run_local_api", lambda host, port, tier_a: calls.append((host, port, tier_a)))
    result = CliRunner().invoke(app, ["serve", "--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert calls == [("0.0.0.0", 18091, False)]


def test_score_ensemble_runtime_failure_exits_three(tmp_path, monkeypatch):
    evidence = write_file(tmp_path / "evidence.txt", "Policy evidence.")
    claim = write_file(tmp_path / "claim.txt", "The claim.")
    support = tmp_path / "support"
    nli = tmp_path / "nli"
    support.mkdir()
    nli.mkdir()
    monkeypatch.setattr(cli, "diagnose_ensemble", fail_runtime)

    result = CliRunner().invoke(app, ["score-ensemble", "--evidence", str(evidence), "--claim", str(claim),
                                      "--support-model", str(support), "--nli-model", str(nli)])

    assert_runtime_exit(result, "Unable to score ensemble:")


def test_score_support_runtime_failure_exits_three(tmp_path, monkeypatch):
    evidence = write_file(tmp_path / "evidence.txt", "Policy evidence.")
    claim = write_file(tmp_path / "claim.txt", "The claim.")
    model = tmp_path / "model"
    model.mkdir()
    monkeypatch.setattr(cli, "FactCGScorer", fail_runtime)

    result = CliRunner().invoke(app, ["score-support", "--evidence", str(evidence), "--claim", str(claim),
                                      "--model-dir", str(model)])

    assert_runtime_exit(result, "Unable to score support:")


@pytest.mark.parametrize(
    ("command", "prefix", "scorer_name", "case"),
    [("benchmark-nli", "Unable to run NLI benchmark:", "ModernBertScorer",
      "id: one\n    evidence: Policy evidence.\n    claim: The claim.\n    expected: neutral"),
     ("benchmark-factcg", "Unable to run FactCG benchmark:", "FactCGScorer",
      "id: one\n    evidence: Policy evidence.\n    claim: The claim.\n    supported: false")],
)
def test_model_benchmark_runtime_failure_exits_three(tmp_path, monkeypatch, command, prefix, scorer_name, case):
    suite = write_file(tmp_path / "suite.yaml", f"name: smoke\ncases:\n  - {case}\n")
    model = tmp_path / "model"
    model.mkdir()
    monkeypatch.setattr(cli, scorer_name, fail_runtime)
    args = [command, str(suite), "--model-dir", str(model)]

    result = CliRunner().invoke(app, args)

    assert_runtime_exit(result, prefix)
