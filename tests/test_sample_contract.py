import json
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest
from typer.testing import CliRunner

from grounded.cli import app
from grounded.contracts import GroundedVerificationReport, validate_report


ROOT = Path(__file__).resolve().parents[1]
ANSWER_VERDICTS = ["GROUNDED", "PARTIALLY_GROUNDED", "POLICY_VIOLATION", "NEEDS_REVIEW"]


def test_cli_sample_matches_shared_report_and_schema():
    result = CliRunner().invoke(app, ["sample"])
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    fixture = json.loads((ROOT / "packages/core/grounded/sample_report.json").read_text(encoding="utf-8"))
    schema = json.loads((ROOT / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(report)
    assert report == fixture
    claim = report["claims"][0]
    start, end = claim["answer_span"]
    assert report["answer"][start:end] == claim["text"]
    assert report["sample"] is True
    assert report["answer_verdict"] == "POLICY_VIOLATION"
    assert claim["verdict"] == "CONTRADICTED"
    assert claim["evidence"][0]["role"] == "exception"


def test_contract_rejects_unexplained_scored_claim():
    fixture = json.loads((ROOT / "packages/core/grounded/sample_report.json").read_text(encoding="utf-8"))
    schema = json.loads((ROOT / "schemas/report.schema.json").read_text(encoding="utf-8"))
    fixture["claims"][0]["evidence"] = []
    assert list(Draft202012Validator(schema).iter_errors(fixture))


def test_validate_cli_accepts_sample_and_rejects_invalid_report(tmp_path):
    runner = CliRunner()
    fixture = ROOT / "packages/core/grounded/sample_report.json"
    assert runner.invoke(app, ["validate", str(fixture)]).exit_code == 0
    invalid = tmp_path / "invalid.json"
    invalid.write_text('{"schema_version": "2.0"}', encoding="utf-8")
    assert runner.invoke(app, ["validate", str(invalid)]).exit_code == 2


def test_packaged_schema_matches_repository_schema():
    packaged = ROOT / "packages/core/grounded/report.schema.json"
    canonical = ROOT / "schemas/report.schema.json"
    assert json.loads(packaged.read_text(encoding="utf-8")) == json.loads(canonical.read_text(encoding="utf-8"))


def test_packaged_request_schema_matches_repository_schema():
    packaged = ROOT / "packages/core/grounded/request.schema.json"
    canonical = ROOT / "schemas/request.schema.json"
    assert json.loads(packaged.read_text(encoding="utf-8")) == json.loads(canonical.read_text(encoding="utf-8"))


def test_python_report_model_uses_the_shared_schema():
    fixture = json.loads((ROOT / "packages/core/grounded/sample_report.json").read_text(encoding="utf-8"))
    report = validate_report(fixture)
    assert isinstance(report, GroundedVerificationReport)
    assert report.answer_verdict == "POLICY_VIOLATION"
    assert report.claims[0].evidence[0].role == "exception"

    fixture["claims"][0]["evidence"] = []
    with pytest.raises(ValueError, match="Invalid verification report"):
        validate_report(fixture)


def test_report_spans_are_half_open_unicode_code_point_offsets():
    report = json.loads((ROOT / "packages/core/grounded/sample_report.json").read_text(encoding="utf-8"))
    answer = "📦 Refunds take 5–7 days."
    report["answer"] = answer
    report["claims"][0]["text"] = answer
    report["claims"][0]["answer_span"] = [0, len(answer)]
    start = answer.index("5–7 days")
    report["claims"][0]["slots"] = {"durations": [{
        "range": [5, 7], "unit": "calendar_day", "comparator": None, "anchor": None,
        "span": [start, start + len("5–7 days")], "anchor_span": None, "text": "5–7 days",
    }]}
    assert validate_report(report).claims[0].answer_span == (0, len(answer))

    report["claims"][0]["answer_span"] = [0, len(answer) - 1]
    with pytest.raises(ValueError, match="answer_span"):
        validate_report(report)


@pytest.mark.parametrize("verdict", ANSWER_VERDICTS)
def test_python_report_contract_accepts_all_answer_verdicts(verdict):
    fixture = json.loads((ROOT / "packages/core/grounded/sample_report.json").read_text(encoding="utf-8"))
    fixture["answer_verdict"] = verdict

    report = validate_report(fixture)

    assert report.answer_verdict == verdict
