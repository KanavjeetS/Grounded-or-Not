"""Generate review-only structured diagnostic cases from draft policy rules."""

from copy import deepcopy
from hashlib import sha256
from functools import lru_cache
import json
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
import rfc8785

from grounded.claim_reasoning import diagnose_claim


@lru_cache(maxsize=1)
def _policy_test_run_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("policy-test-run.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


@lru_cache(maxsize=1)
def _policy_test_run_request_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("policy-tests-run-request.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_policy_test_run(result: dict[str, Any]) -> dict[str, Any]:
    """Validate a reviewed test run against the shared cross-language response contract."""
    errors = sorted(_policy_test_run_validator().iter_errors(result),
                    key=lambda error: list(map(str, error.absolute_path)))
    if errors:
        error = errors[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid policy test run at {location}: {error.message}")
    summary = result["summary"]
    cases = result["results"]
    if (summary["total"] != len(cases) or summary["passed"] + summary["failed"] != summary["total"]
            or summary["failed"] != sum(case["status"] == "FAIL" for case in cases)
            or result["status"] != ("PASS" if summary["failed"] == 0 else "FAIL")):
        raise ValueError("Policy test run status, cases, and summary do not agree.")
    if any(case["status"] != ("PASS" if case["expected_diagnostic_verdict"] == case["observed_diagnostic_verdict"] else "FAIL")
           for case in cases):
        raise ValueError("Policy test run contains a case status that disagrees with its verdicts.")
    return result


def validate_policy_test_run_request(
    snapshot: dict[str, Any], rule_set: dict[str, Any], registry: dict[str, Any],
    candidate_suite: dict[str, Any], context: dict[str, Any] | None = None, as_of: str | None = None,
) -> None:
    """Validate the request envelope against the shared cross-language contract."""
    request = {
        "snapshot": snapshot, "rules": rule_set, "registry": registry, "candidate_suite": candidate_suite,
        "customer_context": context or {}, "as_of": as_of,
    }
    errors = sorted(_policy_test_run_request_validator().iter_errors(request),
                    key=lambda error: list(map(str, error.absolute_path)))
    if errors:
        error = errors[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid policy test run request at {location}: {error.message}")


def _contradicting_condition(condition: dict[str, Any], ontology: dict[str, Any]) -> dict[str, Any] | None:
    variable = condition["var"]
    definition = ontology[variable]
    operator = condition["op"]
    value = condition["value"]
    if definition["type"] == "enum":
        values = definition["values"]
        if operator == "==":
            blocked = set(value if isinstance(value, list) else [value])
            alternative = next((candidate for candidate in values if candidate not in blocked), None)
            return {**condition, "value": alternative} if alternative is not None else None
        if operator == "in":
            blocked = set(value)
            alternative = next((candidate for candidate in values if candidate not in blocked), None)
            return {**condition, "value": [alternative]} if alternative is not None else None
        if operator == "!=" and value in values:
            return {**condition, "op": "=="}
    if definition["type"] == "integer":
        minimum, maximum = definition.get("minimum"), definition.get("maximum")
        candidates = {
            "<=": [("<=", value + 1)], "<": [("<", value + 1)],
            ">=": [(">=", value - 1)], ">": [(">", value - 1)],
            "==": [("==", value + 1), ("==", value - 1)], "!=": [("==", value)],
        }.get(operator, [])
        replacement = next(((op, candidate) for op, candidate in candidates
                            if (minimum is None or candidate >= minimum)
                            and (maximum is None or candidate <= maximum)), None)
        if replacement is not None:
            return {**condition, "op": replacement[0], "value": replacement[1]}
    return None


def generate_policy_test_candidates(
    snapshot: dict[str, Any],
    rule_set: dict[str, Any],
    registry: dict[str, Any],
    context: dict[str, Any] | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Create draft cases only when the structured diagnostic yields the target label.

    The result is not an evaluation of natural language, registry quality, policy
    coverage, or production verifier performance.
    """
    context = context or {}
    cases: list[dict[str, Any]] = []
    excluded: list[dict[str, str]] = []
    permissions = [rule for rule in rule_set.get("rules", []) if rule.get("kind") == "PERMISSION"]

    def add_candidate(rule: dict[str, Any], case_id: str, scenario: str,
                      claim: dict[str, Any], expected: str) -> None:
        try:
            diagnostic = diagnose_claim(snapshot, rule_set, claim, registry, context, as_of)
        except (ValueError, KeyError, TypeError) as error:
            excluded.append({"case_id": case_id, "reason": f"Diagnostic rejected candidate: {error}"})
            return
        actual = diagnostic["diagnostic_verdict"]
        if actual != expected:
            excluded.append({"case_id": case_id, "reason": f"Expected {expected}; diagnostic returned {actual}."})
            return
        cases.append({
            "case_id": case_id,
            "rule_id": rule["rule_id"],
            "scenario": scenario,
            "expected_diagnostic_verdict": expected,
            "observed_diagnostic_verdict": actual,
            "claim": claim,
            "review_status": "DRAFT_REQUIRES_POLICY_OWNER_REVIEW",
            "diagnostic_scope": diagnostic["analysis_scope"],
            "coverage_verified": diagnostic["coverage_verified"],
            "registry_review_verified": diagnostic["registry_review_verified"],
        })

    for rule in permissions:
        scope = {key: rule[key] for key in ("subject", "action", "object")}
        full_claim = {**scope, "conditions": deepcopy(rule["conditions"])}
        prefix = rule["rule_id"]
        add_candidate(rule, f"{prefix}:support", "support", full_claim, "SUPPORTED")

        relevant_refs = [reference for reference in registry.get("conditions", [])
                         if reference.get("rule_id") == prefix]
        for reference in relevant_refs:
            index = reference["condition_index"]
            if type(index) is not int or not 0 <= index < len(rule["conditions"]):
                excluded.append({"case_id": f"{prefix}:omit:{index}", "reason": "Registry reference is outside the permission rule."})
                continue
            claim = deepcopy(full_claim)
            claim["conditions"].pop(index)
            add_candidate(rule, f"{prefix}:omit:{index}", "required_condition_omission", claim, "CONDITION_OMITTED")

        for index, condition in enumerate(rule["conditions"]):
            replacement = _contradicting_condition(condition, rule_set["ontology"])
            if replacement is None:
                continue
            claim = deepcopy(full_claim)
            claim["conditions"][index] = replacement
            add_candidate(rule, f"{prefix}:contradict:{index}", "condition_contradiction", claim, "CONTRADICTED")
            break

    result = {
        "schema_version": "0.1",
        "snapshot_id": snapshot.get("snapshot_id"),
        "generation_status": "DRAFT_REQUIRES_POLICY_OWNER_REVIEW",
        "scope": "structured_rules_registry_and_diagnostic_only",
        "coverage_verified": False,
        "registry_review_verified": False,
        "natural_language_coverage": False,
        "cases": cases,
        "excluded_candidates": excluded,
        "summary": {"generated": len(cases), "excluded": len(excluded)},
    }
    return result


def run_reviewed_policy_tests(
    snapshot: dict[str, Any],
    rule_set: dict[str, Any],
    registry: dict[str, Any],
    candidate_suite: dict[str, Any],
    context: dict[str, Any] | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Run a reviewed structured suite against the exact supplied policy bundle.

    Review identities are caller supplied and are not authenticated. Results are
    structured diagnostic regression checks, not natural-language or coverage evidence.
    """
    validate_policy_test_run_request(snapshot, rule_set, registry, candidate_suite, context, as_of)
    if not isinstance(candidate_suite, dict) or candidate_suite.get("generation_status") != "DRAFT_REQUIRES_POLICY_OWNER_REVIEW":
        raise ValueError("Policy test suite must be a generated candidate bundle requiring owner review.")
    if candidate_suite.get("scope") != "structured_rules_registry_and_diagnostic_only":
        raise ValueError("Policy test suite has an unsupported diagnostic scope.")
    if candidate_suite.get("snapshot_id") != snapshot.get("snapshot_id"):
        raise ValueError("Policy test suite belongs to a different snapshot.")
    for flag in ("coverage_verified", "registry_review_verified", "natural_language_coverage"):
        if candidate_suite.get(flag) is not False:
            raise ValueError(f"Policy test suite must keep {flag}=false.")
    actual_context = context or {}
    generated = generate_policy_test_candidates(snapshot, rule_set, registry, actual_context, as_of)
    if set(candidate_suite) != set(generated) or {
        key: value for key, value in candidate_suite.items() if key != "cases"
    } != {key: value for key, value in generated.items() if key != "cases"}:
        raise ValueError("Policy test suite metadata and exclusions do not match regenerated candidates.")
    cases = candidate_suite.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("At least one policy test case is required to run a reviewed suite.")
    generated_by_id = {item["case_id"]: item for item in generated["cases"]}
    if len(cases) != len(generated_by_id):
        raise ValueError("Every generated policy test candidate must be reviewed and included in the suite.")

    allowed_verdicts = {"SUPPORTED", "CONDITION_OMITTED", "CONTRADICTED", "ABSTAIN"}
    seen_case_ids: set[str] = set()
    results: list[dict[str, Any]] = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise ValueError(f"Policy test case {index} must be an object.")
        case_id = case.get("case_id")
        claim = case.get("claim")
        review = case.get("review")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen_case_ids:
            raise ValueError(f"Policy test case {index} must have a unique non-empty case_id.")
        seen_case_ids.add(case_id)
        regenerated_case = generated_by_id.get(case_id)
        if regenerated_case is None or {key: value for key, value in case.items() if key != "review"} != regenerated_case:
            raise ValueError(f"Policy test case {case_id} differs from the regenerated candidate for this bundle.")
        if set(case) != {*regenerated_case, "review"}:
            raise ValueError(f"Policy test case {case_id} contains unsupported fields.")
        if not isinstance(claim, dict):
            raise ValueError(f"Policy test case {case_id} must contain a structured claim object.")
        if not isinstance(review, dict) or set(review) != {"reviewer_decisions", "adjudication"}:
            raise ValueError(f"Policy test case {case_id} has not been reviewed by two reviewers.")
        decisions = review.get("reviewer_decisions")
        if not isinstance(decisions, list) or len(decisions) != 2:
            raise ValueError(f"Policy test case {case_id} requires exactly two reviewer decisions.")
        reviewer_ids: list[str] = []
        reviewer_verdicts: list[str] = []
        for decision in decisions:
            if not isinstance(decision, dict) or set(decision) != {"reviewer_id", "verdict"}:
                raise ValueError(f"Policy test case {case_id} has an invalid reviewer decision.")
            reviewer_id, verdict = decision.get("reviewer_id"), decision.get("verdict")
            if not isinstance(reviewer_id, str) or not reviewer_id.strip() or len(reviewer_id) > 100:
                raise ValueError(f"Policy test case {case_id} reviewer IDs must be non-empty and at most 100 characters.")
            if not isinstance(verdict, str) or verdict not in allowed_verdicts:
                raise ValueError(f"Policy test case {case_id} has an unsupported reviewer verdict.")
            reviewer_ids.append(reviewer_id.strip())
            reviewer_verdicts.append(verdict)
        if len(set(reviewer_ids)) != 2:
            raise ValueError(f"Policy test case {case_id} requires two distinct reviewer IDs.")

        adjudication = review.get("adjudication")
        adjudicator_id: str | None = None
        if reviewer_verdicts[0] == reviewer_verdicts[1]:
            if adjudication is not None:
                raise ValueError(f"Policy test case {case_id} must not include adjudication when reviewers agree.")
            expected = reviewer_verdicts[0]
        else:
            if not isinstance(adjudication, dict) or set(adjudication) != {"reviewer_id", "verdict", "rationale"}:
                raise ValueError(f"Policy test case {case_id} has reviewer disagreement and requires adjudication.")
            adjudicator_id = adjudication.get("reviewer_id")
            adjudicated_verdict = adjudication.get("verdict")
            rationale = adjudication.get("rationale")
            if (not isinstance(adjudicator_id, str) or not adjudicator_id.strip() or len(adjudicator_id) > 100
                    or adjudicator_id.strip() in reviewer_ids):
                raise ValueError(f"Policy test case {case_id} adjudicator must be distinct from both reviewers.")
            if (not isinstance(adjudicated_verdict, str) or adjudicated_verdict not in allowed_verdicts
                    or not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 10_000):
                raise ValueError(f"Policy test case {case_id} adjudication needs a supported verdict and rationale.")
            expected = adjudicated_verdict
            adjudicator_id = adjudicator_id.strip()

        diagnostic = diagnose_claim(snapshot, rule_set, claim, registry, actual_context, as_of)
        observed = diagnostic["diagnostic_verdict"]
        results.append({
            "case_id": case_id,
            "expected_diagnostic_verdict": expected,
            "observed_diagnostic_verdict": observed,
            "status": "PASS" if observed == expected else "FAIL",
            "reviewer_ids": reviewer_ids,
            "adjudicated": reviewer_verdicts[0] != reviewer_verdicts[1],
            "adjudicator_id": adjudicator_id,
        })
    if seen_case_ids != set(generated_by_id):
        raise ValueError("Every generated policy test candidate must be reviewed and included in the suite.")

    suite_identity = {
        "snapshot": snapshot,
        "rules": rule_set,
        "registry": registry,
        "context": actual_context,
        "as_of": as_of,
        "cases": cases,
    }
    try:
        suite_hash = "sha256:" + sha256(rfc8785.dumps(suite_identity)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError(f"Policy test suite cannot be canonically fingerprinted: {error}") from error
    failed = sum(item["status"] == "FAIL" for item in results)
    result = {
        "schema_version": "0.1",
        "snapshot_id": snapshot["snapshot_id"],
        "suite_hash": suite_hash,
        "status": "PASS" if failed == 0 else "FAIL",
        "publication_gate_passed": failed == 0,
        "summary": {"total": len(results), "passed": len(results) - failed, "failed": failed},
        "results": results,
        "reviewer_identities_authenticated": False,
        "coverage_verified": False,
        "registry_review_verified": False,
        "natural_language_coverage": False,
    }
    return validate_policy_test_run(result)
