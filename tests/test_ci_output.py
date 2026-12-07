import json
from pathlib import Path
from xml.etree import ElementTree

import pytest
from typer.testing import CliRunner

from grounded.ci_output import check_exit_code, check_junit, check_sarif
from grounded.cli import app
from grounded.verifier import verify


@pytest.mark.parametrize(("policy", "expected"), [
    (None, [0, 10, 20, 30]),
    ("violation", [0, 0, 20, 0]),
    ("partial", [0, 10, 20, 0]),
    ("review", [0, 10, 20, 30]),
])
def test_failure_policy_matrix(policy, expected):
    verdicts = ["GROUNDED", "PARTIALLY_GROUNDED", "POLICY_VIOLATION", "NEEDS_REVIEW"]
    assert [check_exit_code(verdict, policy) for verdict in verdicts] == expected
    with pytest.raises(ValueError):
        check_exit_code("UNKNOWN", policy)


def test_junit_obeys_gate_without_leaking_answer_or_policy():
    report = verify("Private answer", "Private policy")
    blocked = ElementTree.fromstring(check_junit(report))
    assert blocked.attrib["tests"] == "1" and blocked.attrib["failures"] == "1"
    assert blocked.find("testcase/failure").attrib["message"] == "Answer verdict: NEEDS_REVIEW"
    allowed = check_junit(report, "violation")
    assert ElementTree.fromstring(allowed).attrib["failures"] == "0"
    assert "Private" not in allowed and "Private" not in check_junit(report)


def test_sarif_has_codepoint_spans_and_marks_abstention_as_review(tmp_path):
    answer = "First 😀.\r\nSecond."
    report = verify(answer, "Private policy")
    path = tmp_path / "answer file.txt"
    result = check_sarif(report, path)
    run, = result["runs"]
    assert result["version"] == "2.1.0" and run["columnKind"] == "unicodeCodePoints"
    assert run["properties"]["degraded"] is True
    first, second = run["results"]
    assert first["kind"] == "review" and first["level"] == "none"
    region = first["locations"][0]["physicalLocation"]["region"]
    assert region == {"startLine": 1, "startColumn": 1, "endLine": 1, "endColumn": 9}
    region = second["locations"][0]["physicalLocation"]["region"]
    assert region == {"startLine": 2, "startColumn": 1, "endLine": 2, "endColumn": 8}
    assert "%20" in first["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert "Private policy" not in json.dumps(result) and "First" not in json.dumps(result)


def test_sarif_refuses_incorrect_spans_and_reports_missing_facts(tmp_path):
    report = verify("Answer", "Policy")
    report["claims"][0]["answer_span"] = [0, 2]
    report["missing_required_facts"] = [{"fact": "receipt", "clause": "4.2", "materiality": "procedure"}]
    results = check_sarif(report, tmp_path / "answer.txt")["runs"][0]["results"]
    assert "locations" not in results[0]
    assert results[1]["ruleId"] == "MISSING_REQUIRED_FACT"
    assert "receipt" not in json.dumps(results)


def test_cli_formats_and_failure_policy_preserve_verdict(tmp_path):
    policy, answer = tmp_path / "policy.txt", tmp_path / "answer.txt"
    policy.write_bytes(b"Policy.")
    answer.write_bytes("Answer 🧾.".encode("utf-8"))
    runner = CliRunner()
    args = ["check", "--policy", str(policy), "--answer", str(answer)]
    base = runner.invoke(app, args)
    relaxed = runner.invoke(app, args + ["--fail-on", "violation"])
    assert base.exit_code == 30 and relaxed.exit_code == 0
    assert json.loads(base.stdout) == json.loads(relaxed.stdout)
    for format_name in ("junit", "sarif"):
        result = runner.invoke(app, args + ["--format", format_name])
        assert result.exit_code == 30
        if format_name == "junit":
            assert ElementTree.fromstring(result.stdout).attrib["failures"] == "1"
        else:
            assert json.loads(result.stdout)["runs"][0]["results"][0]["kind"] == "review"
    assert runner.invoke(app, args + ["--fail-on", "unknown"]).exit_code == 2
    assert runner.invoke(app, args + ["--format", "unknown"]).exit_code == 2
