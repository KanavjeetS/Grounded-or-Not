"""CLI file parsers return usage errors for structurally invalid data."""

import json
from pathlib import Path

from typer.testing import CliRunner

from grounded.cli import app
from grounded.policy import compile_text_policies


ROOT = Path(__file__).resolve().parents[1]


def test_check_rejects_non_object_context_json(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    context = tmp_path / "context.json"
    policy.write_text("Refund policy.", encoding="utf-8")
    answer.write_text("You may request a refund.", encoding="utf-8")
    context.write_text("[]", encoding="utf-8")

    result = CliRunner().invoke(
        app,
        ["check", "--policy", str(policy), "--answer", str(answer), "--context", str(context)],
    )

    assert result.exit_code == 2
    assert "Customer context must be an object." in result.stderr
    assert "Traceback" not in result.stderr


def test_compile_rejects_non_object_metadata_json(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "policy.txt").write_text("Refund policy.", encoding="utf-8")
    metadata = tmp_path / "metadata.json"
    metadata.write_text("[]", encoding="utf-8")

    result = CliRunner().invoke(
        app,
        ["compile", str(policies), "--metadata", str(metadata), "--out", str(tmp_path / "draft.json"), "--no-rules"],
    )

    assert result.exit_code == 2
    assert "Policy metadata manifest root must be a JSON object." in result.stderr
    assert "Traceback" not in result.stderr


def test_index_rejects_duplicate_keys_in_snapshot_json(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text('{"status":"draft","status":"published"}', encoding="utf-8")

    result = CliRunner().invoke(app, ["index", str(snapshot), "--out", str(tmp_path / "index")])

    assert result.exit_code == 2
    assert "Duplicate JSON object key: 'status'." in result.stderr
    assert "Traceback" not in result.stderr


def test_eval_rejects_wrong_yaml_root(tmp_path):
    suite = tmp_path / "suite.yaml"
    suite.write_text("- not-a-suite\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["eval", str(suite)])

    assert result.exit_code == 2
    assert "Invalid suite at root" in result.stderr
    assert "Traceback" not in result.stderr


def test_benchmark_rejects_wrong_yaml_root_before_loading_model(tmp_path):
    suite = tmp_path / "suite.yaml"
    suite.write_text("- not-a-suite\n", encoding="utf-8")
    model_dir = tmp_path / "model"
    model_dir.mkdir()

    for command in ("benchmark-nli", "benchmark-factcg"):
        result = CliRunner().invoke(app, [command, str(suite), "--model-dir", str(model_dir)])

        assert result.exit_code == 2
        assert "Benchmark suite must contain name and cases." in result.stderr
        assert "Traceback" not in result.stderr


def test_benchmarks_reject_duplicate_yaml_keys_before_loading_model(tmp_path):
    suite = tmp_path / "suite.yaml"
    suite.write_text("name: first\nname: second\ncases: []\n", encoding="utf-8")
    model_dir = tmp_path / "model"
    model_dir.mkdir()

    for command in ("benchmark-nli", "benchmark-factcg"):
        result = CliRunner().invoke(app, [command, str(suite), "--model-dir", str(model_dir)])

        assert result.exit_code == 2
        assert "duplicate key 'name'" in result.stderr
        assert "Traceback" not in result.stderr


def test_benchmarks_reject_invalid_cases_before_loading_model(tmp_path):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    suites = [
        ("name: empty\ncases: []\n", "nonempty case list"),
        ("name: malformed\ncases:\n  - id: one\n    evidence: policy\n", "unique ID"),
    ]

    for command in ("benchmark-nli", "benchmark-factcg"):
        for content, expected in suites:
            suite = tmp_path / "suite.yaml"
            suite.write_text(content, encoding="utf-8")

            result = CliRunner().invoke(app, [command, str(suite), "--model-dir", str(model_dir)])

            assert result.exit_code == 2
            assert expected in result.stderr
            assert "artifacts" not in result.stderr.lower()
            assert "Traceback" not in result.stderr


def test_eval_rejects_duplicate_yaml_keys_in_gates(tmp_path):
    suite = tmp_path / "suite.yaml"
    suite.write_text("name: minimal\npolicy: Example policy.\ncases:\n  - id: one\n    answer: Hello.\n    expected_answer: NEEDS_REVIEW\n", encoding="utf-8")
    gates = tmp_path / "gates.yaml"
    gates.write_text("min_answer_accuracy: 0.5\nmin_answer_accuracy: 0.6\n", encoding="utf-8")

    result = CliRunner().invoke(app, ["eval", str(suite), "--gates", str(gates)])

    assert result.exit_code == 2
    assert "duplicate key 'min_answer_accuracy'" in result.stderr
    assert "Traceback" not in result.stderr


def test_review_snapshot_rejects_duplicate_keys_in_rules_json(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "policy.txt").write_text("Refund policy.", encoding="utf-8")
    snapshot = compile_text_policies(policies)
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_file = tmp_path / "rules.json"
    rules_file.write_text('{"schema_version":"0.1","schema_version":"0.2"}', encoding="utf-8")
    answer_file = tmp_path / "answer.txt"
    answer_file.write_text("Refunds are available.", encoding="utf-8")

    result = CliRunner().invoke(app, ["review-snapshot", "--snapshot", str(snapshot_file), "--rules", str(rules_file),
                                     "--answer", str(answer_file)])

    assert result.exit_code == 2
    assert "Duplicate JSON object key: 'schema_version'." in result.stderr
    assert "Traceback" not in result.stderr


def test_replay_rejects_duplicate_keys_in_saved_report(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"answer_verdict":"NEEDS_REVIEW","answer_verdict":"GROUNDED"}', encoding="utf-8")
    request = tmp_path / "request.json"
    request.write_text("{}", encoding="utf-8")

    result = CliRunner().invoke(app, ["replay", str(report), "--request", str(request)])

    assert result.exit_code == 2
    assert "Duplicate JSON object key: 'answer_verdict'." in result.stderr
    assert "Traceback" not in result.stderr


def test_object_file_inputs_reject_malformed_documents_without_tracebacks(tmp_path):
    snapshot = ROOT / "examples/refunds/refund-snapshot.json"
    answer = ROOT / "examples/refunds/answer-30-days.txt"
    bad = tmp_path / "not-an-object.json"
    out = tmp_path / "index"

    commands = [
        ["validate", str(bad)],
        ["index", str(bad), "--out", str(out)],
        ["diff", str(snapshot), str(bad)],
        ["validate-rules", str(bad), "--snapshot", str(snapshot)],
        ["analyze-rules", str(bad), "--snapshot", str(snapshot)],
        ["inspect-evidence", str(bad), "--snapshot", str(snapshot)],
        ["analyze-action", str(bad), "--snapshot", str(snapshot), "--subject", "customer",
         "--action", "receive_refund", "--object", "item"],
        ["diagnose-claim", str(bad), "--snapshot", str(snapshot), "--claim",
         str(ROOT / "examples/refunds/structured-claim-30.json"), "--registry",
         str(ROOT / "examples/refunds/required-facts.json")],
        ["review-snapshot", "--snapshot", str(snapshot), "--rules", str(bad), "--answer", str(answer)],
        ["replay", str(bad), "--request", str(bad)],
        ["compare-reviews", str(bad), str(bad)],
        ["compare-duration", "--claim", str(bad), "--policy", str(ROOT / "examples/refunds/duration-policy-14.json")],
    ]
    malformed_documents = [
        ("array root", b"[]"),
        ("scalar root", b"null"),
        ("missing required fields", b"{}"),
        ("wrong field type", b'{"schema_version":[]}'),
        ("truncated JSON", b'{"status":'),
        ("non-standard numeric constant", b'{"score":NaN}'),
        ("invalid UTF-8", b"\xff"),
    ]
    for description, payload in malformed_documents:
        bad.write_bytes(payload)
        for args in commands:
            result = CliRunner().invoke(app, args)
            assert result.exit_code == 2, (description, args, result.stdout, result.stderr)
            assert "Traceback" not in result.stderr, (description, args, result.stderr)
