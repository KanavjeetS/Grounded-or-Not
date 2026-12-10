"""Generate review-only structured diagnostic cases from draft policy rules."""

from copy import deepcopy
from typing import Any

from grounded.claim_reasoning import diagnose_claim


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

    return {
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
