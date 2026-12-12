"""Formal analysis of proposed policy rules using the typed ontology.

This module analyzes rule predicates. It does not decide whether an answer is
grounded or whether an exception takes precedence over a permission.
"""

from itertools import combinations
from typing import Any

import z3  # type: ignore[import-untyped]

from grounded.policy import validate_draft_snapshot, validate_exception_graph, validate_rules
from grounded.symbolic import (SymbolicPolicy, is_effective, parse_as_of, requires_metadata_as_of,
                               source_metadata, validate_context)


def analyze_rules(
    rule_set: dict[str, Any],
    snapshot: dict[str, Any],
    context: dict[str, Any] | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Analyze rule satisfiability, context applicability, and opposite-rule overlaps."""
    validate_draft_snapshot(snapshot)
    errors = validate_rules(rule_set, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))
    exception_errors = validate_exception_graph(rule_set)
    if exception_errors:
        raise ValueError("Invalid exception graph: " + " ".join(exception_errors))
    ontology = rule_set["ontology"]
    context = validate_context(ontology, context)
    if as_of is None and requires_metadata_as_of(rule_set["rules"], snapshot):
        raise ValueError("An as-of date is required when source documents have effective dates.")
    when = parse_as_of(rule_set["rules"], as_of)
    symbolic = SymbolicPolicy(ontology)
    context_terms = symbolic.context_terms(context)
    ordered_rules = sorted(rule_set["rules"], key=lambda rule: rule["rule_id"])
    active: list[tuple[dict[str, Any], Any]] = []
    analyses: list[dict[str, Any]] = []
    metadata_by_rule: dict[str, dict[str, Any]] = {}
    for rule in ordered_rules:
        if not is_effective(rule, when):
            analyses.append({"rule_id": rule["rule_id"], "status": "OUTSIDE_EFFECTIVE_PERIOD"})
            continue
        metadata = source_metadata(rule, snapshot, when)
        if metadata is not None:
            metadata_by_rule[rule["rule_id"]] = metadata
            if metadata["status"] == "OUTSIDE_EFFECTIVE_PERIOD":
                analyses.append({"rule_id": rule["rule_id"], "status": "OUTSIDE_EFFECTIVE_PERIOD",
                                 "document_metadata_status": metadata["status"],
                                 "source_documents": metadata["documents"]})
                continue
            if metadata["status"] != "ACTIVE":
                analyses.append({"rule_id": rule["rule_id"], "status": "UNKNOWN",
                                 "document_metadata_status": metadata["status"],
                                 "source_documents": metadata["documents"]})
                continue
        expression = symbolic.predicate(rule)
        active.append((rule, expression))
        globally_possible, _ = symbolic.check(expression)
        if globally_possible == z3.unsat:
            status = "UNSATISFIABLE"
        elif globally_possible == z3.unknown:
            status = "UNKNOWN"
        else:
            possible, _ = symbolic.check(*context_terms, expression)
            negation, _ = symbolic.check(*context_terms, z3.Not(expression))
            if possible == z3.unknown or negation == z3.unknown:
                status = "UNKNOWN"
            elif possible == z3.unsat:
                status = "INAPPLICABLE"
            elif negation == z3.unsat:
                status = "APPLICABLE"
            else:
                status = "POSSIBLE"
        analysis = {"rule_id": rule["rule_id"], "status": status}
        if metadata is not None:
            analysis["document_metadata_status"] = metadata["status"]
            analysis["source_documents"] = metadata["documents"]
            analysis["document_precedence"] = metadata["precedence"]
            if metadata.get("effective_from") is not None:
                analysis["effective_from"] = metadata["effective_from"]
        analyses.append(analysis)

    overlaps: list[dict[str, Any]] = []
    for (left, left_expr), (right, right_expr) in combinations(active, 2):
        same_action = all(left[field] == right[field] for field in ("subject", "action", "object"))
        opposite = {left["kind"], right["kind"]} == {"PERMISSION", "PROHIBITION"}
        if not (same_action and opposite):
            continue
        result, model = symbolic.check(*context_terms, left_expr, right_expr)
        if result == z3.unsat:
            continue
        left_segment = symbolic.predicate({"conditions": [], "applies_to": left.get("applies_to", {})})
        right_segment = symbolic.predicate({"conditions": [], "applies_to": right.get("applies_to", {})})
        links = []
        for source, target in ((left, right), (right, left)):
            for relation in ("exceptions", "overridden_by"):
                if target["rule_id"] in source[relation]:
                    links.append({"source": source["rule_id"], "relation": relation, "target": target["rule_id"]})
        overlap: dict[str, Any] = {
            "rules": [left["rule_id"], right["rule_id"]],
            "status": "OVERLAP" if result == z3.sat else "UNKNOWN", "links": links,
        }
        if result == z3.sat and model is not None:
            # A pair is minimal here: each rule is independently required for
            # this specific permission/prohibition overlap.
            overlap["minimal_conflicting_rule_set"] = [left["rule_id"], right["rule_id"]]
            relevant_variables = set(context)
            for rule in (left, right):
                relevant_variables.update(rule.get("applies_to", {}))
                relevant_variables.update(condition["var"] for condition in rule["conditions"])
            facts: dict[str, Any] = {}
            for name in sorted(relevant_variables):
                value = model.eval(symbolic.variables[name], model_completion=True)
                kind = ontology[name]["type"]
                if kind == "boolean":
                    facts[name] = z3.is_true(value)
                elif kind == "integer":
                    facts[name] = value.as_long()
                elif kind == "number":
                    fraction = value.as_fraction()
                    facts[name] = fraction.numerator if fraction.denominator == 1 else str(fraction)
                else:
                    facts[name] = value.as_string()
            overlap["overlap_witness"] = {"facts": facts}
        left_metadata, right_metadata = metadata_by_rule.get(left["rule_id"]), metadata_by_rule.get(right["rule_id"])
        left_overridden = right["rule_id"] in left["overridden_by"]
        right_overridden = left["rule_id"] in right["overridden_by"]
        if result == z3.sat and left_overridden and right_overridden:
            overlap.update({"resolution_status": "AMBIGUOUS_OVERRIDE_CYCLE",
                            "conflicting_rules": sorted([left["rule_id"], right["rule_id"]])})
        elif result == z3.sat and left_overridden:
            overlap.update({"resolution_status": "RESOLVED_BY_EXPLICIT_OVERRIDE",
                            "higher_precedence_rule": right["rule_id"],
                            "lower_precedence_rule": left["rule_id"]})
        elif result == z3.sat and right_overridden:
            overlap.update({"resolution_status": "RESOLVED_BY_EXPLICIT_OVERRIDE",
                            "higher_precedence_rule": left["rule_id"],
                            "lower_precedence_rule": right["rule_id"]})
        elif links:
            overlap["resolution_status"] = "EXPLICIT_LINK_PRESENT"
        elif result == z3.sat:
            left_outside_right, _ = symbolic.check(left_segment, z3.Not(right_segment))
            right_outside_left, _ = symbolic.check(right_segment, z3.Not(left_segment))
            if left_outside_right == z3.unknown or right_outside_left == z3.unknown:
                overlap["resolution_status"] = "UNKNOWN"
            elif left_outside_right == z3.unsat and right_outside_left == z3.sat:
                overlap.update({"resolution_status": "RESOLVED_BY_RULE_SCOPE_SPECIFICITY",
                                "higher_precedence_rule": left["rule_id"], "lower_precedence_rule": right["rule_id"]})
            elif right_outside_left == z3.unsat and left_outside_right == z3.sat:
                overlap.update({"resolution_status": "RESOLVED_BY_RULE_SCOPE_SPECIFICITY",
                                "higher_precedence_rule": right["rule_id"], "lower_precedence_rule": left["rule_id"]})
            elif (left_metadata and right_metadata and left_metadata["precedence"] is not None and
                  right_metadata["precedence"] is not None):
                if left_metadata["precedence"] == right_metadata["precedence"]:
                    overlap["resolution_status"] = "UNRESOLVED_PRECEDENCE_TIE"
                else:
                    higher, lower = ((left, right) if left_metadata["precedence"] > right_metadata["precedence"] else (right, left))
                    overlap["resolution_status"] = "RESOLVED_BY_DOCUMENT_PRECEDENCE"
                    overlap["higher_precedence_rule"] = higher["rule_id"]
                    overlap["lower_precedence_rule"] = lower["rule_id"]
            if overlap.get("resolution_status") == "UNRESOLVED_PRECEDENCE_TIE" or not links:
                left_start = left.get("effective", {}).get("from") or (left_metadata or {}).get("effective_from")
                right_start = right.get("effective", {}).get("from") or (right_metadata or {}).get("effective_from")
                if (overlap.get("resolution_status") in {None, "UNRESOLVED_PRECEDENCE_TIE", "UNRESOLVED_PRECEDENCE"} and
                    left_start is not None and right_start is not None and left_start != right_start):
                    higher, lower = ((left, right) if left_start > right_start else (right, left))
                    overlap["resolution_status"] = "RESOLVED_BY_LATER_EFFECTIVE_DATE"
                    overlap["higher_precedence_rule"] = higher["rule_id"]
                    overlap["lower_precedence_rule"] = lower["rule_id"]
            else:
                overlap["resolution_status"] = "UNRESOLVED_PRECEDENCE"
        else:
            overlap["resolution_status"] = "UNKNOWN"
        overlaps.append(overlap)
    return {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"],
            "as_of": as_of, "rules": analyses, "opposing_rule_overlaps": overlaps}
