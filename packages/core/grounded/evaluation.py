"""Evaluate a verifier against labelled, answer-level regression cases."""

from collections import Counter
import math
from xml.etree import ElementTree

from jsonschema import Draft202012Validator

from grounded.verifier import verify


ANSWER_VERDICTS = ["GROUNDED", "PARTIALLY_GROUNDED", "POLICY_VIOLATION", "NEEDS_REVIEW"]
CLAIM_VERDICTS = ["SUPPORTED", "CONDITION_OMITTED", "CONTRADICTED", "UNSUPPORTED", "OFF_TOPIC", "NOT_CHECKWORTHY", "ABSTAIN"]

SUITE_SCHEMA = {
    "type": "object", "required": ["name", "policy", "cases"], "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "minLength": 1, "pattern": r"^[^\x00-\x1f]+$"},
        "policy": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "cases": {"type": "array", "minItems": 1, "items": {
            "type": "object", "required": ["id", "answer", "expected_answer"], "additionalProperties": False,
            "properties": {
                "id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]*$"},
                "description": {"type": "string"},
                "answer": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "question": {"type": "string"},
                "customer_context": {"type": "object"},
                "conversation": {"type": "array", "items": {"type": "object", "required": ["role", "content"],
                    "properties": {"role": {"enum": ["user", "assistant"]}, "content": {"type": "string"}},
                    "additionalProperties": False}},
                "expected_answer": {"enum": ANSWER_VERDICTS},
                "expected_claims": {"type": "array", "items": {"enum": CLAIM_VERDICTS}},
                "expected_findings": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
                "comparison_answer": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "replay": {"type": "boolean"}
            }
        }}
    }
}


def unsafe_pass_upper_bound(unsafe: int, violations: int, alpha: float = 0.05) -> float | None:
    """Calculate a one-sided exact binomial upper confidence bound."""
    if violations == 0:
        return None
    if unsafe == violations:
        return 1.0
    if unsafe == 0:
        return -math.expm1(math.log(alpha) / violations)

    # Solve P(X <= unsafe | p) = alpha by bisection. Accumulate the binomial
    # lower tail in log space to avoid underflow for large test sets.
    target = math.log(alpha)
    lower, upper = 0.0, 1.0
    for _ in range(60):
        p = (lower + upper) / 2
        if p >= 1.0:
            upper = p
            continue
        log_p, log_q = math.log(p), math.log1p(-p)
        term = violations * log_q
        total = term
        for count in range(1, unsafe + 1):
            term += math.log(violations - count + 1) - math.log(count) + log_p - log_q
            high, low = max(total, term), min(total, term)
            total = high + math.log1p(math.exp(low - high))
        if total > target:
            lower = p
        else:
            upper = p
    return upper


def evaluate_suite(suite: dict) -> dict:
    """Run labelled cases with the shared verifier and report measurable counts."""
    errors = list(Draft202012Validator(SUITE_SCHEMA).iter_errors(suite))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        raise ValueError(f"Invalid suite at {'.'.join(map(str, error.absolute_path)) or 'root'}: {error.message}")
    ids = [case["id"] for case in suite["cases"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Evaluation case IDs must be unique.")

    results = []
    confusion = {expected: {actual: 0 for actual in ANSWER_VERDICTS} for expected in ANSWER_VERDICTS}
    for case in suite["cases"]:
        options = {"question": case.get("question", ""), "customer_context": case.get("customer_context"),
                   "conversation": case.get("conversation")}
        report = verify(case["answer"], suite["policy"], **options)
        if case.get("replay"):
            # The release contract requires two replicas, which this local harness
            # cannot create. Keep it visible as pending even if local hashes match.
            results.append({"id": case["id"], "status": "skipped", "reasons": ["Two-replica canonical replay is not available in the local evaluator."]})
            continue
        expected = case["expected_answer"]
        actual = report["answer_verdict"]
        if actual not in ANSWER_VERDICTS:
            raise ValueError(f"Verifier returned an unknown answer verdict for {case['id']}.")
        confusion[expected][actual] += 1
        reasons = []
        if actual != expected:
            reasons.append(f"Expected answer {expected}, received {actual}.")
        if "expected_claims" in case:
            actual_claims = [claim["verdict"] for claim in report["claims"]]
            if Counter(case["expected_claims"]) != Counter(actual_claims):
                reasons.append("Claim verdicts differ from the expected multiset.")
        findings = {item.get("code") for item in report.get("security_findings", [])}
        if report.get("missing_required_facts"):
            findings.add("MISSING_REQUIRED_FACT")
        for finding in case.get("expected_findings", []):
            if finding not in findings:
                reasons.append(f"Expected finding {finding} is absent.")
        if "comparison_answer" in case:
            comparison = verify(case["comparison_answer"], suite["policy"], **options)
            if comparison["answer_verdict"] != actual:
                reasons.append("Answer verdict changed relative to the comparison answer.")
        results.append({"id": case["id"], "status": "failed" if reasons else "passed",
                        "expected_answer": expected, "actual_answer": actual, "reasons": reasons})

    count = sum(sum(row.values()) for row in confusion.values())
    correct = sum(confusion[label][label] for label in ANSWER_VERDICTS)
    reviews = sum(row["NEEDS_REVIEW"] for row in confusion.values())
    violations = sum(confusion["POLICY_VIOLATION"].values())
    unsafe = confusion["POLICY_VIOLATION"]["GROUNDED"]
    return {"suite": suite["name"], "statistical_scope": "unsafe-pass bound is one-sided and assumes independent representative samples", "cases": results, "confusion": confusion,
            "metrics": {"evaluated_answers": count, "answer_accuracy": correct / count if count else None,
                        "abstention_rate": reviews / count if count else None,
                        "material_violation_answers": violations, "unsafe_passes": unsafe,
                        "unsafe_pass_rate": unsafe / violations if violations else None,
                        "unsafe_pass_upper_95": unsafe_pass_upper_bound(unsafe, violations)}}


def evaluate_gates(result: dict, gates: dict) -> list[dict]:
    """Compare explicitly configured descriptive metrics with their thresholds."""
    definitions = {"min_answer_accuracy": ("answer_accuracy", "min"),
                   "max_abstention_rate": ("abstention_rate", "max"),
                   "max_unsafe_pass_rate": ("unsafe_pass_rate", "max"),
                   "max_unsafe_pass_upper_95": ("unsafe_pass_upper_95", "max")}
    if not isinstance(gates, dict) or not gates:
        raise ValueError("Gates must be a nonempty mapping of metric thresholds.")
    unknown = set(gates) - definitions.keys()
    if unknown:
        raise ValueError("Unknown gate: " + ", ".join(sorted(unknown)))
    checks = []
    for name, threshold in sorted(gates.items()):
        if type(threshold) not in (int, float) or not 0 <= threshold <= 1 or not math.isfinite(threshold):
            raise ValueError(f"Gate {name} must be a number between 0 and 1.")
        metric, direction = definitions[name]
        measured = result["metrics"][metric]
        passed = measured is not None and (measured >= threshold if direction == "min" else measured <= threshold)
        checks.append({"gate": name, "threshold": threshold, "measured": measured, "passed": passed})
    return checks


def to_junit(result: dict) -> str:
    """Serialize case outcomes to JUnit XML without including customer text."""
    cases = list(result["cases"])
    for gate in result.get("gates", []):
        reason = f"Measured {gate['measured']}; threshold {gate['threshold']}."
        cases.append({"id": f"gate.{gate['gate']}", "status": "passed" if gate["passed"] else "failed",
                      "reasons": [] if gate["passed"] else [reason]})
    root = ElementTree.Element("testsuite", {"name": result["suite"], "tests": str(len(cases)),
        "failures": str(sum(case["status"] == "failed" for case in cases)),
        "skipped": str(sum(case["status"] == "skipped" for case in cases))})
    for case in cases:
        element = ElementTree.SubElement(root, "testcase", {"name": case["id"], "classname": result["suite"]})
        if case["status"] in {"failed", "skipped"}:
            kind = "failure" if case["status"] == "failed" else "skipped"
            ElementTree.SubElement(element, kind, {"message": " ".join(case["reasons"])})
    return ElementTree.tostring(root, encoding="unicode", xml_declaration=True)
