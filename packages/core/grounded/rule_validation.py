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
    require_source_coverage_review: bool = False,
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
        coverage_reviews = rule_set.get("source_coverage_reviews", [])
        if coverage_reviews or require_source_coverage_review:
            reviews_by_clause = {item["clause_id"]: item for item in coverage_reviews}
            clauses_by_id = {item["clause_id"]: item for item in snapshot["clauses"]}
            for clause_id in sorted(set(clauses_by_id) - set(reviews_by_clause)):
                errors.append(f"{clause_id}: source coverage review is missing.")
            for clause_id, item in reviews_by_clause.items():
                if item["review"]["status"] != "approved":
                    errors.append(f"{clause_id}: source coverage review is not approved.")
                elif len(item["review"]["by"]) < 2:
                    errors.append(f"{clause_id}: source coverage review requires two distinct reviewer IDs.")
                if item["disposition"] == "UNRESOLVED":
                    errors.append(f"{clause_id}: source coverage disposition is unresolved.")
                if item["disposition"] == "GOVERNING":
                    selected = set(item["rule_ids"])
                    start, end = clauses_by_id[clause_id]["chars"]
                    intervals = sorted(
                        source["chars"]
                        for rule in rule_set["rules"] if rule["rule_id"] in selected
                        for source in rule["source"] if source["clause"] == clause_id
                    )
                    cursor = start
                    for citation_start, citation_end in intervals:
                        if citation_start > cursor:
                            break
                        cursor = max(cursor, citation_end)
                    if cursor < end:
                        errors.append(f"{clause_id}: governing source coverage review does not cite the full clause text.")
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
