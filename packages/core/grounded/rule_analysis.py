"""Formal analysis of proposed policy rules using the typed ontology.

This module analyzes rule predicates. It does not decide whether an answer is
grounded or whether an exception takes precedence over a permission.
"""

from itertools import combinations

import z3

from grounded.policy import validate_rules
from grounded.symbolic import SymbolicPolicy, is_effective, parse_as_of, validate_context


def analyze_rules(rule_set: dict, snapshot: dict, context: dict | None = None, as_of: str | None = None) -> dict:
    """Analyze rule satisfiability, context applicability, and opposite-rule overlaps."""
    errors = validate_rules(rule_set, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))
    ontology = rule_set["ontology"]
    context = validate_context(ontology, context)
    when = parse_as_of(rule_set["rules"], as_of)
    symbolic = SymbolicPolicy(ontology)
    context_terms = symbolic.context_terms(context)
    ordered_rules = sorted(rule_set["rules"], key=lambda rule: rule["rule_id"])
    active = []
    analyses = []
    for rule in ordered_rules:
        if not is_effective(rule, when):
            analyses.append({"rule_id": rule["rule_id"], "status": "OUTSIDE_EFFECTIVE_PERIOD"})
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
        analyses.append({"rule_id": rule["rule_id"], "status": status})

    overlaps = []
    for (left, left_expr), (right, right_expr) in combinations(active, 2):
        same_action = all(left[field] == right[field] for field in ("subject", "action", "object"))
        opposite = {left["kind"], right["kind"]} == {"PERMISSION", "PROHIBITION"}
        if not (same_action and opposite):
            continue
        result, _ = symbolic.check(*context_terms, left_expr, right_expr)
        if result == z3.unsat:
            continue
        links = []
        for source, target in ((left, right), (right, left)):
            for relation in ("exceptions", "overridden_by"):
                if target["rule_id"] in source[relation]:
                    links.append({"source": source["rule_id"], "relation": relation, "target": target["rule_id"]})
        overlaps.append({"rules": [left["rule_id"], right["rule_id"]],
                         "status": "OVERLAP" if result == z3.sat else "UNKNOWN", "links": links})
    return {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"],
            "as_of": as_of, "rules": analyses, "opposing_rule_overlaps": overlaps}
