"""Formal analysis of proposed policy rules using the typed ontology.

This module analyzes rule predicates. It does not decide whether an answer is
grounded or whether an exception takes precedence over a permission.
"""

from datetime import date
from itertools import combinations
import math

import z3

from grounded.policy import validate_rules


def _value_matches(definition: dict, value: object) -> bool:
    kind = definition["type"]
    if kind == "integer":
        return type(value) is int
    if kind == "number":
        return type(value) is int or (type(value) is float and math.isfinite(value))
    if kind == "boolean":
        return type(value) is bool
    if kind == "string":
        return isinstance(value, str)
    return isinstance(value, str) and value in definition["values"]


def analyze_rules(rule_set: dict, snapshot: dict, context: dict | None = None, as_of: str | None = None) -> dict:
    """Analyze rule satisfiability, context applicability, and opposite-rule overlaps."""
    errors = validate_rules(rule_set, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))
    context = {} if context is None else context
    if not isinstance(context, dict):
        raise ValueError("Customer context must be an object.")
    ontology = rule_set["ontology"]
    for name, value in context.items():
        if name not in ontology or not _value_matches(ontology[name], value):
            raise ValueError(f"Invalid customer context value for {name!r}.")

    if as_of is None and any("effective" in rule for rule in rule_set["rules"]):
        raise ValueError("An as-of date is required when rules have effective dates.")
    try:
        when = date.fromisoformat(as_of) if as_of is not None else None
        if when is not None and as_of != when.isoformat():
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("The as-of date must be in YYYY-MM-DD format.") from error

    variables = {}
    domain = []
    for name, definition in sorted(ontology.items()):
        kind = definition["type"]
        constructor = {"integer": z3.Int, "number": z3.Real, "boolean": z3.Bool, "string": z3.String, "enum": z3.String}[kind]
        variables[name] = constructor(name)
        if kind == "enum":
            domain.append(z3.Or([variables[name] == value for value in definition["values"]]))

    def literal(variable: str, value: object):
        if ontology[variable]["type"] == "number":
            return z3.RealVal(str(value))
        return value

    def predicate(rule: dict):
        terms = []
        for name, values in sorted(rule.get("applies_to", {}).items()):
            terms.append(z3.Or([variables[name] == literal(name, value) for value in values]))
        for condition in rule["conditions"]:
            name, op, value = condition["var"], condition["op"], condition["value"]
            variable = variables[name]
            if op == "in":
                terms.append(z3.Or([variable == literal(name, item) for item in value]))
                continue
            value = literal(name, value)
            terms.append({
                "==": lambda: variable == value,
                "!=": lambda: variable != value,
                "<": lambda: variable < value,
                "<=": lambda: variable <= value,
                ">": lambda: variable > value,
                ">=": lambda: variable >= value,
            }[op]())
        return z3.And(terms)

    def check(*constraints):
        solver = z3.Solver()
        solver.set(rlimit=100_000)
        solver.add(*domain, *constraints)
        return solver.check()

    context_terms = [variables[name] == literal(name, value) for name, value in sorted(context.items())]
    ordered_rules = sorted(rule_set["rules"], key=lambda rule: rule["rule_id"])
    active = []
    analyses = []
    for rule in ordered_rules:
        effective = rule.get("effective")
        if effective and (when < date.fromisoformat(effective["from"]) or
                          (effective["to"] is not None and when >= date.fromisoformat(effective["to"]))):
            analyses.append({"rule_id": rule["rule_id"], "status": "OUTSIDE_EFFECTIVE_PERIOD"})
            continue
        expression = predicate(rule)
        active.append((rule, expression))
        globally_possible = check(expression)
        if globally_possible == z3.unsat:
            status = "UNSATISFIABLE"
        elif globally_possible == z3.unknown:
            status = "UNKNOWN"
        else:
            possible = check(*context_terms, expression)
            negation = check(*context_terms, z3.Not(expression))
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
        result = check(*context_terms, left_expr, right_expr)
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
