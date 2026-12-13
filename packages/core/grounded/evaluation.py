"""Evaluate a verifier against labelled, answer-level regression cases."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
import json
import math
from typing import Any
from xml.etree import ElementTree

from jsonschema import Draft202012Validator
import rfc8785

from grounded.contracts import validate_request
from grounded.verifier import PIPELINE_VERSION, verify


ANSWER_VERDICTS = ["GROUNDED", "PARTIALLY_GROUNDED", "POLICY_VIOLATION", "NEEDS_REVIEW"]
CLAIM_VERDICTS = ["SUPPORTED", "CONDITION_OMITTED", "CONTRADICTED", "UNSUPPORTED", "OFF_TOPIC", "NOT_CHECKWORTHY", "ABSTAIN"]


@lru_cache(maxsize=1)
def _evaluation_response_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("evaluation-response.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def validate_evaluation_response(result: dict[str, Any]) -> None:
    """Enforce the shared wire contract before returning CLI or API results."""
    try:
        wire_value = json.loads(json.dumps(result, allow_nan=False))
    except (TypeError, ValueError) as json_error:
        raise RuntimeError(f"Generated evaluation response is not valid JSON: {json_error}") from json_error
    errors = sorted(_evaluation_response_validator().iter_errors(wire_value),
                    key=lambda error: list(map(str, error.absolute_path)))
    if errors:
        error = errors[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise RuntimeError(f"Generated evaluation response violates its contract at {location}: {error.message}")

SUITE_SCHEMA = {
    "type": "object", "required": ["name", "policy", "cases"], "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "minLength": 1, "pattern": r"^[^\x00-\x1f]+$"},
        "policy": {"type": "string", "minLength": 1, "pattern": r"\S"},
        "label_provenance": {"type": "object", "required": ["dataset_id", "split", "adjudication_artifact_sha256", "reviewed_claims", "answer_labels_included"],
                             "properties": {
                                 "dataset_id": {"type": "string", "pattern": r"^sha256:[0-9a-f]{64}$"},
                                 "split": {"enum": ["fitting", "calibration", "held_out"]},
                                 "adjudication_artifact_sha256": {"type": "string", "pattern": r"^sha256:[0-9a-f]{64}$"},
                                 "reviewed_claims": {"type": "integer", "minimum": 1},
                                 "answer_labels_included": {"type": "boolean"},
                                 "reviewed_answers": {"type": "integer", "minimum": 1},
                                 "split_audit": {"type": "object", "required": ["sha256", "report"], "properties": {
                                     "sha256": {"type": "string", "pattern": r"^sha256:[0-9a-f]{64}$"},
                                     "report": {"type": "object"},
                                 }, "additionalProperties": False},
                             }, "additionalProperties": False},
        "cases": {"type": "array", "minItems": 1, "items": {
            "type": "object", "required": ["id", "answer"], "additionalProperties": False,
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
                "material_violation": {"type": "boolean"},
                "domain": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "expected_claims": {"type": "array", "items": {"oneOf": [
                    {"enum": CLAIM_VERDICTS},
                    {"type": "object", "required": ["answer_span", "verdict"], "properties": {
                        "answer_span": {"type": "array", "items": {"type": "integer", "minimum": 0},
                                        "minItems": 2, "maxItems": 2},
                        "verdict": {"enum": CLAIM_VERDICTS},
                        "material_violation": {"type": "boolean"},
                    }, "additionalProperties": False},
                ]}},
                "claim_annotations_complete": {"type": "boolean"},
                "expected_findings": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
                "comparison_answer": {"type": "string", "minLength": 1, "pattern": r"\S"},
                "replay": {"type": "boolean"}
            },
            "anyOf": [
                {"required": ["expected_answer"]},
                {"required": ["expected_claims", "claim_annotations_complete"]},
            ]
        }}
    },
    "allOf": [
        {"if": {"required": ["label_provenance"], "properties": {"label_provenance": {"required": ["answer_labels_included"], "properties": {"answer_labels_included": {"const": True}}}}},
         "then": {"properties": {
             "label_provenance": {"required": ["reviewed_answers"]},
             "cases": {"items": {"required": ["expected_answer", "material_violation"]}},
         }}},
        {"if": {"required": ["label_provenance"], "properties": {"label_provenance": {"required": ["answer_labels_included"], "properties": {"answer_labels_included": {"const": False}}}}},
         "then": {"properties": {"label_provenance": {"not": {"required": ["reviewed_answers"]}}}}},
    ]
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


def wilson_interval(successes: int, trials: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    """Return the two-sided 95% Wilson score interval for a binomial proportion."""
    if trials == 0:
        return None
    proportion = successes / trials
    z_squared = z * z
    denominator = 1 + z_squared / trials
    center = (proportion + z_squared / (2 * trials)) / denominator
    margin = (z / denominator) * math.sqrt(
        (proportion * (1 - proportion) / trials) + (z_squared / (4 * trials * trials))
    )
    return max(0.0, center - margin), min(1.0, center + margin)


def evaluate_suite(suite: dict[str, Any]) -> dict[str, Any]:
    """Run labelled cases with the shared verifier and report measurable counts."""
    errors = list(Draft202012Validator(SUITE_SCHEMA).iter_errors(suite))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        raise ValueError(f"Invalid suite at {'.'.join(map(str, error.absolute_path)) or 'root'}: {error.message}")
    for case in suite["cases"]:
        request: dict[str, object] = {
            "answer": case["answer"], "policy_set": suite["policy"],
            "question": case.get("question", ""),
        }
        for field in ("customer_context", "conversation"):
            if field in case:
                request[field] = case[field]
        try:
            validate_request(request)
        except ValueError as error:
            raise ValueError(f"Invalid request in evaluation case {case['id']}: {error}") from error
    try:
        suite_sha256 = sha256(rfc8785.dumps(suite)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Evaluation suite cannot be represented as canonical JSON.") from error
    ids = [case["id"] for case in suite["cases"]]
    if len(ids) != len(set(ids)):
        raise ValueError("Evaluation case IDs must be unique.")
    for case in suite["cases"]:
        if "expected_answer" not in case and (case.get("claim_annotations_complete") is not True
                                                or not isinstance(case.get("expected_claims"), list)):
            raise ValueError(f"Case {case['id']} without expected_answer requires complete exact-span claim annotations.")
        expected_claims = case.get("expected_claims", [])
        if expected_claims and isinstance(expected_claims[0], dict):
            if not all(isinstance(item, dict) for item in expected_claims):
                raise ValueError(f"Case {case['id']} cannot mix label-only and span-annotated expected claims.")
            if case.get("claim_annotations_complete") is not True:
                raise ValueError(f"Case {case['id']} span annotations must declare claim_annotations_complete: true.")
            spans: set[tuple[int, int]] = set()
            for item in expected_claims:
                start, end = item["answer_span"]
                if (type(start) is not int or type(end) is not int or start >= end or end > len(case["answer"])
                        or not case["answer"][start:end].strip()):
                    raise ValueError(f"Case {case['id']} has an invalid expected claim span.")
                span = (start, end)
                if span in spans:
                    raise ValueError(f"Case {case['id']} has duplicate expected claim spans.")
                spans.add(span)
        elif "claim_annotations_complete" in case:
            if "expected_claims" not in case or expected_claims or case["claim_annotations_complete"] is not True:
                raise ValueError(f"Case {case['id']} claim_annotations_complete requires a complete span-annotated expected_claims list.")

    results: list[dict[str, Any]] = []
    evaluated: list[dict[str, Any]] = []
    annotated_claim_rows: list[dict[str, Any]] = []
    annotated_case_domains: dict[str, str] = {}
    confusion: dict[str, dict[str, int]] = {
        expected: {actual: 0 for actual in ANSWER_VERDICTS} for expected in ANSWER_VERDICTS
    }
    for case in suite["cases"]:
        options = {"question": case.get("question", ""), "customer_context": case.get("customer_context"),
                   "conversation": case.get("conversation")}
        report = verify(case["answer"], suite["policy"], **options)
        if case.get("replay"):
            # The release contract requires two replicas, which this local harness
            # cannot create. Keep it visible as pending even if local hashes match.
            results.append({"id": case["id"], "status": "skipped", "reasons": ["Two-replica canonical replay is not available in the local evaluator."]})
            continue
        actual = report["answer_verdict"]
        if actual not in ANSWER_VERDICTS:
            raise ValueError(f"Verifier returned an unknown answer verdict for {case['id']}.")
        reasons = []
        expected = case.get("expected_answer")
        if expected is not None:
            confusion[expected][actual] += 1
            evaluated.append({"expected": expected, "actual": actual,
                              "material": case.get("material_violation", expected == "POLICY_VIOLATION"),
                              "material_label_explicit": "material_violation" in case,
                              "domain": case.get("domain", "unspecified")})
            if actual != expected:
                reasons.append(f"Expected answer {expected}, received {actual}.")
        if "expected_claims" in case:
            actual_claims = [claim["verdict"] for claim in report["claims"]]
            expected_claims = case["expected_claims"]
            if case.get("claim_annotations_complete") is True:
                domain = case.get("domain", "unspecified")
                annotated_case_domains[case["id"]] = domain
                expected_by_span = {tuple(item["answer_span"]): item for item in expected_claims}
                actual_by_span = {tuple(claim["answer_span"]): claim for claim in report["claims"]}
                for span, expected_claim in expected_by_span.items():
                    actual_claim = actual_by_span.get(span)
                    annotated_claim_rows.append({
                        "case_id": case["id"], "domain": case.get("domain", "unspecified"),
                        "expected": expected_claim["verdict"],
                        "actual": actual_claim["verdict"] if actual_claim else None,
                        "span_matched": actual_claim is not None,
                        "material_violation": expected_claim.get("material_violation"),
                    })
                    if actual_claim is None:
                        reasons.append(f"Expected claim span {list(span)} is missing from the report.")
                    elif actual_claim["verdict"] != expected_claim["verdict"]:
                        reasons.append(f"Claim span {list(span)} expected {expected_claim['verdict']}, received {actual_claim['verdict']}.")
                for span, actual_claim in actual_by_span.items():
                    if span not in expected_by_span:
                        annotated_claim_rows.append({
                            "case_id": case["id"], "domain": case.get("domain", "unspecified"),
                            "expected": None, "actual": actual_claim["verdict"], "span_matched": False,
                            "material_violation": False,
                        })
                        reasons.append(f"Unexpected report claim span {list(span)} is absent from the complete annotations.")
            elif Counter(expected_claims) != Counter(actual_claims):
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
        case_result = {"id": case["id"], "status": "failed" if reasons else "passed",
                       "actual_answer": actual, "reasons": reasons}
        if expected is not None:
            case_result["expected_answer"] = expected
        else:
            case_result["evaluation_scope"] = "claims_only"
        results.append(case_result)

    def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
        count = len(rows)
        correct = sum(row["expected"] == row["actual"] for row in rows)
        reviews = sum(row["actual"] == "NEEDS_REVIEW" for row in rows)
        violations = sum(row["material"] for row in rows)
        unsafe = sum(row["material"] and row["actual"] == "GROUNDED" for row in rows)
        explicit = sum(row["material_label_explicit"] for row in rows)
        return {"evaluated_answers": count, "answer_accuracy": correct / count if count else None,
                "abstention_rate": reviews / count if count else None,
                "automatic_coverage": (count - reviews) / count if count else None,
                "explicit_material_labels": explicit,
                "material_label_coverage": explicit / count if count else None,
                "material_violation_answers": violations, "unsafe_passes": unsafe,
                "unsafe_pass_rate": unsafe / violations if violations else None,
                "unsafe_pass_upper_95": unsafe_pass_upper_bound(unsafe, violations)}

    def claim_metrics(rows: list[dict[str, Any]], total_cases: int,
                      annotated_case_ids: set[str]) -> dict[str, Any] | None:
        if not annotated_case_ids:
            return None
        expected_count = sum(row["expected"] is not None for row in rows)
        actual_count = sum(row["actual"] is not None for row in rows)
        matched = sum(row["span_matched"] for row in rows)
        correct = sum(row["span_matched"] and row["expected"] == row["actual"] for row in rows)
        material_rows = [row for row in rows if row["material_violation"] is not None]
        explicitly_labelled_material_rows = [row for row in material_rows if row["expected"] is not None]
        material_positive = [row for row in explicitly_labelled_material_rows if row["material_violation"] is True]
        predicted_material = [row for row in material_rows if row["actual"] in {"CONTRADICTED", "CONDITION_OMITTED"}]
        material_true_positive = sum(row["material_violation"] is True and row["actual"] in {"CONTRADICTED", "CONDITION_OMITTED"}
                                     for row in material_rows)
        material_precision = (material_true_positive / len(predicted_material) if predicted_material else None)
        material_recall = (material_true_positive / len(material_positive) if material_positive else None)
        material_recall_ci_95 = wilson_interval(material_true_positive, len(material_positive))
        per_label: dict[str, dict[str, float | int | tuple[float, float] | None]] = {}
        for label in CLAIM_VERDICTS:
            true_positive = sum(row["expected"] == label and row["actual"] == label for row in rows)
            false_positive = sum(row["actual"] == label and row["expected"] != label for row in rows)
            false_negative = sum(row["expected"] == label and row["actual"] != label for row in rows)
            precision = true_positive / (true_positive + false_positive) if true_positive + false_positive else None
            recall_trials = true_positive + false_negative
            recall = true_positive / recall_trials if recall_trials else None
            recall_ci_95 = wilson_interval(true_positive, recall_trials)
            f1 = (2 * precision * recall / (precision + recall)
                  if precision is not None and recall is not None and precision + recall else 0.0
                  if precision is not None and recall is not None else None)
            per_label[label] = {"true_positive": true_positive, "false_positive": false_positive,
                                "false_negative": false_negative, "precision": precision,
                                "recall": recall, "recall_ci_95": recall_ci_95, "f1": f1}
        return {
            "annotated_cases": len(annotated_case_ids),
            "claim_annotation_coverage": len(annotated_case_ids) / total_cases if total_cases else None,
            "expected_claims": expected_count, "reported_claims": actual_count,
            "matched_claim_spans": matched, "missing_claims": expected_count - matched,
            "extra_claims": actual_count - matched,
            "claim_span_precision": matched / actual_count if actual_count else None,
            "claim_span_recall": matched / expected_count if expected_count else None,
            "claim_label_accuracy": correct / (expected_count + actual_count - matched)
            if expected_count + actual_count - matched else None,
            "explicit_material_claim_labels": len(explicitly_labelled_material_rows),
            "material_claim_label_coverage": len(explicitly_labelled_material_rows) / expected_count if expected_count else None,
            "material_claims": len(material_positive),
            "material_claim_precision": material_precision,
            "material_claim_recall": material_recall,
            "material_claim_recall_ci_95": material_recall_ci_95,
            "per_label": per_label,
        }

    by_domain = {domain: metrics([row for row in evaluated if row["domain"] == domain])
                 for domain in sorted({row["domain"] for row in evaluated})}
    claim_results = claim_metrics(annotated_claim_rows, len(suite["cases"]), set(annotated_case_domains))
    claim_results_by_domain = {
        domain: claim_metrics([row for row in annotated_claim_rows if row["domain"] == domain],
                              sum(case.get("domain", "unspecified") == domain for case in suite["cases"]),
                              {case_id for case_id, case_domain in annotated_case_domains.items() if case_domain == domain})
        for domain in sorted({case.get("domain", "unspecified") for case in suite["cases"]})
    }
    result = {"suite": suite["name"], "suite_sha256": suite_sha256, "verifier_pipeline": PIPELINE_VERSION,
            "statistical_scope": "unsafe-pass bound is one-sided and assumes independent representative samples", "cases": results, "confusion": confusion,
            "material_label_method": "explicit label, or POLICY_VIOLATION fallback when absent",
            "metrics": metrics(evaluated), "domains": by_domain,
            "claim_metrics": claim_results, "claim_metrics_by_domain": claim_results_by_domain}
    if "label_provenance" in suite:
        result["label_provenance"] = suite["label_provenance"]
    validate_evaluation_response(result)
    return result


def evaluate_gates(result: dict[str, Any], gates: dict[str, Any]) -> list[dict[str, Any]]:
    """Compare explicitly configured descriptive metrics with their thresholds."""
    definitions = {"min_answer_accuracy": ("answer_accuracy", "min"),
                   "max_abstention_rate": ("abstention_rate", "max"),
                   "min_automatic_coverage": ("automatic_coverage", "min"),
                   "min_evaluated_answers": ("evaluated_answers", "min"),
                   "min_material_violation_answers": ("material_violation_answers", "min"),
                   "max_unsafe_pass_rate": ("unsafe_pass_rate", "max"),
                   "max_unsafe_pass_upper_95": ("unsafe_pass_upper_95", "max")}
    metadata_gates = {"require_label_split", "require_answer_labels"}
    count_gates = {"min_evaluation_domains"}
    claim_definitions = {
        "min_claim_annotation_coverage": "claim_annotation_coverage",
        "min_claim_span_precision": "claim_span_precision",
        "min_claim_span_recall": "claim_span_recall",
        "min_claim_label_accuracy": "claim_label_accuracy",
        "min_material_claim_label_coverage": "material_claim_label_coverage",
        "min_material_claim_precision": "material_claim_precision",
        "min_material_claim_recall": "material_claim_recall",
        "min_contradicted_recall": ("per_label", "CONTRADICTED", "recall"),
        "min_condition_omitted_recall": ("per_label", "CONDITION_OMITTED", "recall"),
    }
    if not isinstance(gates, dict) or not gates:
        raise ValueError("Gates must be a nonempty mapping of metric thresholds.")
    unknown = set(gates) - definitions.keys() - claim_definitions.keys() - metadata_gates - count_gates
    if unknown:
        raise ValueError("Unknown gate: " + ", ".join(sorted(unknown)))
    checks: list[dict[str, Any]] = []
    for name, threshold in sorted(gates.items()):
        if name == "require_label_split":
            if threshold != "held_out":
                raise ValueError("Gate require_label_split must be 'held_out'.")
            provenance = result.get("label_provenance")
            measured = provenance.get("split") if isinstance(provenance, dict) else None
            source_dataset_id = provenance.get("dataset_id") if isinstance(provenance, dict) else None
            split_audit = provenance.get("split_audit") if isinstance(provenance, dict) else None
            report = split_audit.get("report") if isinstance(split_audit, dict) else None
            audit_valid = False
            if isinstance(split_audit, dict) and isinstance(report, dict):
                try:
                    expected_audit_digest = "sha256:" + sha256(rfc8785.dumps(report)).hexdigest()
                    split_cases = report.get("split_cases")
                    datasets = report.get("datasets")
                    audit_valid = (
                        split_audit.get("sha256") == expected_audit_digest
                        and report.get("valid") is True
                        and report.get("passed") is True
                        and report.get("leakage_free") is True
                        and report.get("source_groups_complete") is True
                        and report.get("source_group_requirement_enabled") is True
                        and report.get("all_splits_present") is True
                        and report.get("all_splits_requirement_enabled") is True
                        and report.get("cross_split_source_groups") == 0
                        and report.get("ungrouped_cases") == 0
                        and isinstance(split_cases, dict)
                        and all(type(split_cases.get(part)) is int and split_cases[part] > 0
                                for part in ("fitting", "calibration", "held_out"))
                        and isinstance(datasets, list)
                        and any(item.get("dataset_id") == source_dataset_id
                                and item.get("split") == "held_out" for item in datasets if isinstance(item, dict))
                    )
                except (TypeError, ValueError):
                    audit_valid = False
            claim_result = result.get("claim_metrics")
            reviewed_claims = provenance.get("reviewed_claims") if isinstance(provenance, dict) else None
            complete_claim_labels = (
                isinstance(claim_result, dict)
                and claim_result.get("claim_annotation_coverage") == 1
                and type(reviewed_claims) is int
                and reviewed_claims > 0
                and reviewed_claims == claim_result.get("expected_claims")
            )
            passed = measured == "held_out" and complete_claim_labels and audit_valid
            check = {"gate": name, "threshold": threshold, "measured": measured, "passed": passed}
            if any(case["status"] == "skipped" for case in result["cases"]):
                check.update({"passed": False, "reason": "The suite contains skipped cases."})
            elif measured != "held_out":
                check["reason"] = "This gate requires adjudicated held-out claim-label provenance."
            elif not complete_claim_labels:
                check["reason"] = "This gate requires complete exact-span claim labels whose reviewed count matches the suite."
            elif not audit_valid:
                check["reason"] = "This gate requires an integrity-checked split audit with all three source-group-complete splits and no cross-split reuse."
            checks.append(check)
            continue
        if name == "require_answer_labels":
            if threshold is not True:
                raise ValueError("Gate require_answer_labels must be true.")
            provenance = result.get("label_provenance")
            included = provenance.get("answer_labels_included") is True if isinstance(provenance, dict) else False
            reviewed_answers = provenance.get("reviewed_answers") if isinstance(provenance, dict) else None
            evaluation_metrics = result["metrics"]
            expected_answer_count = len(result["cases"])
            complete_answer_labels = (
                included
                and type(reviewed_answers) is int
                and reviewed_answers == expected_answer_count
                and evaluation_metrics.get("evaluated_answers") == expected_answer_count
                and evaluation_metrics.get("explicit_material_labels") == expected_answer_count
                and evaluation_metrics.get("material_label_coverage") == 1
                and evaluation_metrics.get("answer_accuracy") is not None
            )
            measured = complete_answer_labels
            check = {"gate": name, "threshold": True, "measured": measured, "passed": measured}
            if any(case["status"] == "skipped" for case in result["cases"]):
                check.update({"passed": False, "reason": "The suite contains skipped cases."})
            elif not included:
                check["reason"] = "This gate requires direct adjudicated answer labels for every case."
            elif not complete_answer_labels:
                check["reason"] = "Direct answer label count and explicit material labels must cover every evaluated case."
            checks.append(check)
            continue
        if name == "min_evaluation_domains":
            if type(threshold) is not int or threshold < 1:
                raise ValueError(f"Gate {name} must be a positive integer.")
            measured = sum(
                1 for domain, domain_metrics in result["domains"].items()
                if domain != "unspecified" and domain_metrics["evaluated_answers"] > 0
            )
            direction = "min"
        elif name in {"min_evaluated_answers", "min_material_violation_answers"}:
            if type(threshold) is not int or threshold < 1:
                raise ValueError(f"Gate {name} must be a positive integer.")
            metric, direction = definitions[name]
            measured = result["metrics"][metric]
        elif type(threshold) not in (int, float) or not 0 <= threshold <= 1 or not math.isfinite(threshold):
            raise ValueError(f"Gate {name} must be a number between 0 and 1.")
        if name in claim_definitions:
            metric_path = claim_definitions[name]
            claim_result = result.get("claim_metrics")
            measured = None
            if claim_result is not None:
                if isinstance(metric_path, tuple):
                    measured = claim_result[metric_path[0]][metric_path[1]][metric_path[2]]
                else:
                    measured = claim_result[metric_path]
            direction = "min"
        elif name not in {"min_evaluation_domains", "min_evaluated_answers", "min_material_violation_answers"}:
            metric, direction = definitions[name]
            measured = result["metrics"][metric]
        passed = measured is not None and (measured >= threshold if direction == "min" else measured <= threshold)
        check = {"gate": name, "threshold": threshold, "measured": measured, "passed": passed}
        if any(case["status"] == "skipped" for case in result["cases"]):
            check.update({"passed": False, "reason": "The suite contains skipped cases."})
        elif name in {"max_unsafe_pass_rate", "max_unsafe_pass_upper_95", "min_material_violation_answers"} and result["metrics"].get("material_label_coverage") != 1:
            check.update({"passed": False, "reason": "Every evaluated answer needs an explicit material-violation label."})
        elif name in claim_definitions and name != "min_claim_annotation_coverage" and (
            claim_result is None or claim_result["claim_annotation_coverage"] != 1
        ):
            check.update({"passed": False, "reason": "Every case needs complete exact-span claim annotations for claim-level gates."})
        elif name in {"min_material_claim_precision", "min_material_claim_recall"} and (
            claim_result is None or claim_result["material_claim_label_coverage"] != 1
        ):
            check.update({"passed": False, "reason": "Every annotated claim needs an explicit material-violation label for material claim gates."})
        checks.append(check)
    return checks


def to_junit(result: dict[str, Any]) -> str:
    """Serialize case outcomes to JUnit XML without including customer text."""
    cases = list(result["cases"])
    for gate in result.get("gates", []):
        reason = f"Measured {gate['measured']}; threshold {gate['threshold']}."
        if gate.get("reason"):
            reason += " " + gate["reason"]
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
