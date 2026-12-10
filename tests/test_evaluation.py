import json
from pathlib import Path
from xml.etree import ElementTree

import pytest
from typer.testing import CliRunner
import yaml

from grounded.cli import app
from grounded.evaluation import evaluate_gates, evaluate_suite, to_junit, unsafe_pass_upper_bound


ROOT = Path(__file__).resolve().parents[1]


def test_canonical_suite_reports_current_abstention_and_pending_replay():
    suite = yaml.safe_load((ROOT / "eval/suites/refunds-canonical.yaml").read_text(encoding="utf-8"))
    result = evaluate_suite(suite)
    assert len(result["cases"]) == 14
    assert result["metrics"]["evaluated_answers"] == 13
    assert result["metrics"]["material_violation_answers"] == 5
    assert result["metrics"]["abstention_rate"] == 1.0
    assert result["metrics"]["unsafe_passes"] == 0
    assert result["claim_metrics"] is None
    assert result["cases"][-1]["status"] == "skipped"
    assert any("PROMPT_INJECTION" in reason for reason in result["cases"][-2]["reasons"])
    assert any("AMBIGUOUS_REFERENCE" in reason for reason in result["cases"][-3]["reasons"])
    xml = ElementTree.fromstring(to_junit(result))
    assert xml.attrib["tests"] == "14"
    assert xml.attrib["failures"] == "13"
    assert xml.attrib["skipped"] == "1"


def test_gates_fail_when_denominator_is_missing():
    suite = {"name": "small", "policy": "Policy", "cases": [{"id": "one", "answer": "Answer", "expected_answer": "GROUNDED"}]}
    result = evaluate_suite(suite)
    checks = evaluate_gates(result, {"max_unsafe_pass_rate": 0.01, "max_abstention_rate": 0.15})
    assert all(not check["passed"] for check in checks)
    assert next(check for check in checks if check["gate"] == "max_unsafe_pass_rate")["measured"] is None
    claim_gate = evaluate_gates(result, {"min_claim_label_accuracy": 0.95})[0]
    assert claim_gate["passed"] is False
    assert "complete exact-span claim annotations" in claim_gate["reason"]
    with pytest.raises(ValueError, match="Unknown gate"):
        evaluate_gates(result, {"typo": 1})
    with pytest.raises(ValueError, match="between 0 and 1"):
        evaluate_gates(result, {"max_abstention_rate": True})


def test_exact_unsafe_pass_upper_bound():
    assert unsafe_pass_upper_bound(0, 0) is None
    assert unsafe_pass_upper_bound(10, 10) == 1.0
    assert unsafe_pass_upper_bound(0, 300) == pytest.approx(1 - 0.05 ** (1 / 300))
    bound = unsafe_pass_upper_bound(1, 10)
    assert bound is not None
    assert (1 - bound) ** 10 + 10 * bound * (1 - bound) ** 9 == pytest.approx(0.05, abs=1e-10)
    assert bound == pytest.approx(0.3941633, abs=1e-6)


def test_span_annotated_claim_metrics_and_release_gates(monkeypatch):
    answer = "Claim."
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": "NEEDS_REVIEW",
        "claims": [{"answer_span": [0, len(answer)], "verdict": "CONTRADICTED"}],
        "missing_required_facts": [],
    })
    suite = {"name": "span-labelled", "policy": "Policy", "cases": [{
        "id": "claim-1", "answer": answer, "expected_answer": "NEEDS_REVIEW", "domain": "refunds",
        "expected_claims": [{"answer_span": [0, len(answer)], "verdict": "CONTRADICTED", "material_violation": True}],
        "claim_annotations_complete": True,
    }]}

    result = evaluate_suite(suite)

    assert result["cases"][0]["status"] == "passed"
    assert result["claim_metrics"]["claim_annotation_coverage"] == 1
    assert result["claim_metrics"]["claim_span_precision"] == 1
    assert result["claim_metrics"]["claim_span_recall"] == 1
    assert result["claim_metrics"]["claim_label_accuracy"] == 1
    assert result["claim_metrics"]["per_label"]["CONTRADICTED"]["recall"] == 1
    low, high = result["claim_metrics"]["per_label"]["CONTRADICTED"]["recall_ci_95"]
    assert low == pytest.approx(0.206543, abs=1e-5)
    assert high == 1
    assert result["claim_metrics"]["material_claim_label_coverage"] == 1
    assert result["claim_metrics"]["material_claim_precision"] == 1
    assert result["claim_metrics"]["material_claim_recall"] == 1
    low, high = result["claim_metrics"]["material_claim_recall_ci_95"]
    assert low == pytest.approx(0.206543, abs=1e-5)
    assert high == 1
    assert result["claim_metrics_by_domain"]["refunds"]["material_claim_recall"] == 1
    assert evaluate_gates(result, {
        "min_claim_annotation_coverage": 1,
        "min_claim_span_precision": 0.95,
        "min_claim_span_recall": 0.95,
        "min_claim_label_accuracy": 0.95,
        "min_material_claim_label_coverage": 1,
        "min_material_claim_precision": 0.95,
        "min_material_claim_recall": 0.95,
        "min_contradicted_recall": 0.95,
    }) == [
        {"gate": "min_claim_annotation_coverage", "threshold": 1, "measured": 1, "passed": True},
        {"gate": "min_claim_label_accuracy", "threshold": 0.95, "measured": 1, "passed": True},
        {"gate": "min_claim_span_precision", "threshold": 0.95, "measured": 1, "passed": True},
        {"gate": "min_claim_span_recall", "threshold": 0.95, "measured": 1, "passed": True},
        {"gate": "min_contradicted_recall", "threshold": 0.95, "measured": 1, "passed": True},
        {"gate": "min_material_claim_label_coverage", "threshold": 1, "measured": 1, "passed": True},
        {"gate": "min_material_claim_precision", "threshold": 0.95, "measured": 1, "passed": True},
        {"gate": "min_material_claim_recall", "threshold": 0.95, "measured": 1, "passed": True},
    ]


def test_span_annotated_claim_metrics_fail_on_missing_spans_and_incomplete_labels(monkeypatch):
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": "NEEDS_REVIEW",
        "claims": [{"answer_span": [0, 5], "verdict": "CONTRADICTED"}],
        "missing_required_facts": [],
    })
    suite = {"name": "span-mismatch", "policy": "Policy", "cases": [{
        "id": "claim-1", "answer": "Claim.", "expected_answer": "NEEDS_REVIEW",
        "expected_claims": [{"answer_span": [0, 6], "verdict": "CONTRADICTED"}],
        "claim_annotations_complete": True,
    }]}
    result = evaluate_suite(suite)
    assert result["claim_metrics"]["claim_span_precision"] == 0
    assert result["claim_metrics"]["claim_span_recall"] == 0
    assert result["claim_metrics"]["per_label"]["CONTRADICTED"]["recall"] == 0
    assert evaluate_gates(result, {"min_contradicted_recall": 0.95})[0]["passed"] is False
    material_gate = evaluate_gates(result, {"min_material_claim_recall": 0.95})[0]
    assert material_gate["passed"] is False
    assert "explicit material-violation label" in material_gate["reason"]

    suite["cases"][0]["claim_annotations_complete"] = False
    with pytest.raises(ValueError, match="claim_annotations_complete: true"):
        evaluate_suite(suite)


def test_extra_predicted_claims_count_as_span_and_material_false_positives(monkeypatch):
    answer = "Bad. Extra."
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": "NEEDS_REVIEW",
        "claims": [
            {"answer_span": [0, 4], "verdict": "CONTRADICTED"},
            {"answer_span": [5, len(answer)], "verdict": "CONTRADICTED"},
        ],
        "missing_required_facts": [],
    })
    suite = {"name": "extra-claim", "policy": "Policy", "cases": [{
        "id": "claim-1", "answer": answer, "expected_answer": "NEEDS_REVIEW",
        "expected_claims": [{"answer_span": [0, 4], "verdict": "CONTRADICTED", "material_violation": True}],
        "claim_annotations_complete": True,
    }]}

    result = evaluate_suite(suite)
    claim_metrics = result["claim_metrics"]
    assert result["cases"][0]["status"] == "failed"
    assert claim_metrics["claim_span_precision"] == 0.5
    assert claim_metrics["claim_span_recall"] == 1
    assert claim_metrics["claim_label_accuracy"] == 0.5
    assert claim_metrics["per_label"]["CONTRADICTED"]["precision"] == 0.5
    assert claim_metrics["material_claim_precision"] == 0.5
    assert claim_metrics["material_claim_recall"] == 1


def test_complete_zero_claim_annotations_count_toward_coverage(monkeypatch):
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": "GROUNDED", "claims": [], "missing_required_facts": [],
    })
    suite = {"name": "zero-claims", "policy": "Policy", "cases": [{
        "id": "claim-free-1", "answer": "Hello.", "expected_answer": "GROUNDED", "domain": "greetings",
        "expected_claims": [], "claim_annotations_complete": True,
    }, {"id": "claim-free-2", "answer": "Hi.", "expected_answer": "GROUNDED", "domain": "greetings"}]}

    result = evaluate_suite(suite)

    assert result["claim_metrics"]["annotated_cases"] == 1
    assert result["claim_metrics"]["claim_annotation_coverage"] == 0.5
    assert result["claim_metrics"]["expected_claims"] == 0
    assert result["claim_metrics"]["reported_claims"] == 0
    assert result["claim_metrics"]["claim_span_precision"] is None
    assert result["claim_metrics"]["claim_span_recall"] is None
    assert result["claim_metrics_by_domain"]["greetings"]["claim_annotation_coverage"] == 0.5


def test_explicit_material_labels_include_omissions_in_unsafe_passes(monkeypatch):
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": {"unsafe": "GROUNDED", "review": "NEEDS_REVIEW", "safe": "GROUNDED"}[answer],
        "claims": [], "missing_required_facts": []})
    suite = {"name": "labelled", "policy": "Policy", "cases": [
        {"id": "omission", "answer": "unsafe", "expected_answer": "PARTIALLY_GROUNDED", "material_violation": True, "domain": "refunds"},
        {"id": "review", "answer": "review", "expected_answer": "POLICY_VIOLATION", "material_violation": True, "domain": "refunds"},
        {"id": "safe", "answer": "safe", "expected_answer": "GROUNDED", "material_violation": False, "domain": "billing"},
    ]}
    result = evaluate_suite(suite)
    assert result["metrics"]["material_violation_answers"] == 2
    assert result["metrics"]["unsafe_passes"] == 1
    assert result["metrics"]["unsafe_pass_rate"] == 0.5
    assert result["metrics"]["automatic_coverage"] == pytest.approx(2 / 3)
    assert result["metrics"]["material_label_coverage"] == 1
    assert result["domains"]["refunds"]["unsafe_pass_rate"] == 0.5
    assert result["domains"]["billing"]["unsafe_pass_rate"] is None
    assert evaluate_gates(result, {"max_unsafe_pass_rate": 0.5})[0]["passed"] is True
    assert evaluate_gates(result, {"min_material_violation_answers": 3})[0]["passed"] is False
    assert evaluate_gates(result, {"min_material_violation_answers": 2})[0]["passed"] is True
    with pytest.raises(ValueError, match="positive integer"):
        evaluate_gates(result, {"min_material_violation_answers": 1.5})
    del suite["cases"][0]["material_violation"]
    incomplete = evaluate_suite(suite)
    gate = evaluate_gates(incomplete, {"max_unsafe_pass_rate": 1})[0]
    assert gate["passed"] is False and "explicit" in gate["reason"]


def test_skipped_cases_cannot_pass_a_quality_gate():
    suite = {"name": "partial", "policy": "Policy", "cases": [
        {"id": "one", "answer": "Answer", "expected_answer": "NEEDS_REVIEW", "material_violation": False},
        {"id": "skipped", "answer": "Answer", "expected_answer": "NEEDS_REVIEW", "replay": True},
    ]}
    result = evaluate_suite(suite)
    gate = evaluate_gates(result, {"min_answer_accuracy": 1})[0]
    assert gate["measured"] == 1 and gate["passed"] is False
    assert "skipped" in gate["reason"]
    result["gates"] = [gate]
    assert "skipped cases" in to_junit(result)


def test_cli_junit_contains_case_and_gate_failures(tmp_path):
    suite = ROOT / "eval/suites/refunds-canonical.yaml"
    gates = tmp_path / "gates.yaml"
    gates.write_text("max_abstention_rate: 0.15\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["eval", str(suite), "--gates", str(gates), "--format", "junit"])
    assert result.exit_code == 10
    root = ElementTree.fromstring(result.stdout)
    assert root.attrib["tests"] == "15"
    assert root.attrib["failures"] == "14"
    assert root.find("./testcase[@name='gate.max_abstention_rate']/failure") is not None
    assert "Your clearance jacket" not in result.stdout


def test_case_validation_and_context_sensitive_report_identity(tmp_path):
    invalid = {"name": "suite", "policy": "Policy", "cases": [{"id": "x", "answer": "Answer", "expected_answer": "NOPE"}]}
    suite_path = tmp_path / "invalid.json"
    suite_path.write_text(json.dumps(invalid), encoding="utf-8")
    result = CliRunner().invoke(app, ["eval", str(suite_path)])
    assert result.exit_code == 2
    from grounded.verifier import verify
    basic = verify("Answer", "Policy", customer_context={"plan": "basic"})
    premium = verify("Answer", "Policy", customer_context={"plan": "premium"})
    assert basic["report_id"] != premium["report_id"]
    with pytest.raises(ValueError):
        verify("Answer", "Policy", customer_context={"value": float("nan")})
