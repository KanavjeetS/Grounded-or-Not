"""CLI file parsers return usage errors for structurally invalid data."""

from typer.testing import CliRunner

from grounded.cli import app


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
