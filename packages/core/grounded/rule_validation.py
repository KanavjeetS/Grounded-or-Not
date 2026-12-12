"""Shared rule-set validation for CLI and local API workflows."""

from typing import Any

from grounded.policy import validate_draft_snapshot, validate_exception_graph, validate_rules
from grounded.rule_analysis import analyze_rules


def validate_rule_set(
    snapshot: dict[str, Any],
    rule_set: dict[str, Any],
    *,
    as_of: str | None = None,
    for_publication: bool = False,
) -> list[str]:
    """Validate rule structure, precedence, and optional publication readiness."""
    validate_draft_snapshot(snapshot)
    errors = validate_rules(rule_set, snapshot)
    if errors:
        return errors

    if for_publication:
        if not rule_set["rules"]:
            errors.append("A publishable rule set must contain at least one rule.")
        for rule in rule_set["rules"]:
            if rule["review"]["status"] != "approved":
                errors.append(f"{rule['rule_id']}: rule is not approved.")
            elif len(rule["review"]["by"]) < 2:
                errors.append(f"{rule['rule_id']}: approval requires two distinct reviewer IDs.")
        for binding in rule_set.get("claim_bindings", []):
            if binding["review"]["status"] != "approved":
                errors.append(f"{binding['binding_id']}: claim phrase binding is not approved.")
            elif len(binding["review"]["by"]) < 2:
                errors.append(f"{binding['binding_id']}: phrase binding approval requires two distinct reviewer IDs.")
        errors.extend(validate_exception_graph(rule_set))
        if errors:
            return errors

    analysis = analyze_rules(rule_set, snapshot, as_of=as_of)
    for overlap in analysis["opposing_rule_overlaps"]:
        if overlap.get("resolution_status") in {
            "UNRESOLVED_PRECEDENCE", "UNRESOLVED_PRECEDENCE_TIE", "AMBIGUOUS_OVERRIDE_CYCLE", "UNKNOWN",
        }:
            errors.append(
                f"Unresolved overlap between {', '.join(overlap['rules'])}: "
                f"{overlap['resolution_status']}."
            )
    return errors
