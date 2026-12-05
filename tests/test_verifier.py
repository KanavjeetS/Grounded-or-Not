import json
from pathlib import Path

from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from grounded.cli import app
from grounded.verifier import verify


def test_unverified_answer_is_retained_and_marked_for_review():
    answer = "Refunds are allowed. 🧾 Unless final-sale."
    report = verify(answer, "Final-sale items are not refundable.", "Can I return it?")
    assert report["answer_verdict"] == "NEEDS_REVIEW"
    assert report["risk_score"] is None
    assert report["provenance"]["degraded"] is True
    claim = report["claims"][0]
    assert claim["verdict"] == "ABSTAIN"
    assert answer[slice(*claim["answer_span"])] == answer
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)


def test_report_identity_is_stable_and_depends_on_all_inputs():
    report = verify("Answer", "Policy", "Question")
    assert report == verify("Answer", "Policy", "Question")
    assert report["report_id"] != verify("Answer", "Policy", "Another question")["report_id"]
    assert report["report_id"] != verify("Answer", "Another policy", "Question")["report_id"]


def test_check_cli_returns_review_exit_and_rejects_empty_input(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    policy.write_text("No refunds for clearance items.", encoding="utf-8")
    answer.write_text("You can return it.", encoding="utf-8")
    result = CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)])
    assert result.exit_code == 30
    assert json.loads(result.stdout)["answer_verdict"] == "NEEDS_REVIEW"
    answer.write_text("  ", encoding="utf-8")
    assert CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)]).exit_code == 2


def test_check_cli_context_changes_report_identity(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    context = tmp_path / "context.json"
    policy.write_text("A policy.", encoding="utf-8")
    answer.write_text("An answer.", encoding="utf-8")
    context.write_text('{"plan": "premium"}', encoding="utf-8")
    runner = CliRunner()
    args = ["check", "--policy", str(policy), "--answer", str(answer)]
    without = json.loads(runner.invoke(app, args).stdout)
    with_context = json.loads(runner.invoke(app, args + ["--context", str(context)]).stdout)
    assert without["report_id"] != with_context["report_id"]
    context.write_text("not json", encoding="utf-8")
    assert runner.invoke(app, args + ["--context", str(context)]).exit_code == 2


def test_cli_preserves_original_line_endings_for_offsets(tmp_path):
    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    policy.write_bytes(b"A policy.\r\n")
    original = "First line.\r\n📦 Within two weeks of delivery."
    answer.write_bytes(original.encode("utf-8"))
    result = CliRunner().invoke(app, ["check", "--policy", str(policy), "--answer", str(answer)])
    assert result.exit_code == 30
    report = json.loads(result.stdout)
    assert report["answer"] == original
    duration, = report["claims"][0]["slots"]["durations"]
    assert original[slice(*duration["span"])] == "Within two weeks"
    assert original[slice(*duration["anchor_span"])] == "delivery"
