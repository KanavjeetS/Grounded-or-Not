"""Translate validated Policy IR predicates into isolated Z3 contexts."""

from datetime import date
import math
from typing import Any

import z3  # type: ignore[import-untyped]


def value_matches(definition: dict[str, Any], value: Any) -> bool:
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


def validate_context(
    ontology: dict[str, Any], context: dict[str, Any] | None
) -> dict[str, Any]:
    context = {} if context is None else context
    if not isinstance(context, dict):
        raise ValueError("Customer context must be an object.")
    for name, value in context.items():
        if name not in ontology or not value_matches(ontology[name], value):
            raise ValueError(f"Invalid customer context value for {name!r}.")
        definition = ontology[name]
        if (("minimum" in definition and value < definition["minimum"]) or
            ("maximum" in definition and value > definition["maximum"])):
            raise ValueError(f"Customer context value for {name!r} is outside its ontology bounds.")
    return context


def parse_as_of(rules: list[dict[str, Any]], as_of: str | None) -> date | None:
    if as_of is None and any("effective" in rule for rule in rules):
        raise ValueError("An as-of date is required when rules have effective dates.")
    try:
        when = date.fromisoformat(as_of) if as_of is not None else None
        if when is not None and as_of != when.isoformat():
            raise ValueError
        return when
    except (TypeError, ValueError) as error:
        raise ValueError("The as-of date must be in YYYY-MM-DD format.") from error


def is_effective(rule: dict[str, Any], when: date | None) -> bool:
    effective = rule.get("effective")
    if not effective:
        return True
    if when is None:
        raise ValueError("An as-of date is required for rules with effective dates.")
    return when >= date.fromisoformat(effective["from"]) and (
        effective["to"] is None or when < date.fromisoformat(effective["to"]))


def source_metadata(
    rule: dict[str, Any], snapshot: dict[str, Any], when: date | None
) -> dict[str, Any] | None:
    """Resolve source-document activity and a single precedence rank for a rule.

    ``None`` means the cited documents have no metadata (legacy draft behavior).
    Multiple cited documents with different ranks remain unresolved.
    """
    clauses = {clause["clause_id"]: clause for clause in snapshot["clauses"]}
    documents = {document["document_id"]: document for document in snapshot["documents"]}
    identifiers = sorted({clauses[source["clause"]]["document_id"] for source in rule["source"]})
    records = [documents[identifier].get("metadata") for identifier in identifiers]
    if not any(record is not None for record in records):
        return None
    if any(record is None for record in records):
        return {"status": "UNKNOWN", "precedence": None, "documents": identifiers}
    if when is None:
        raise ValueError("An as-of date is required when source documents have effective dates.")
    active = [when >= date.fromisoformat(record["effective"]["from"]) and
              (record["effective"]["to"] is None or when < date.fromisoformat(record["effective"]["to"]))
              for record in records]
    if not any(active):
        return {"status": "OUTSIDE_EFFECTIVE_PERIOD", "precedence": None, "documents": identifiers}
    if not all(active):
        return {"status": "UNKNOWN", "precedence": None, "documents": identifiers}
    ranks = {record["precedence"] for record in records}
    if len(ranks) != 1:
        return {"status": "UNKNOWN", "precedence": None, "documents": identifiers}
    effective_from = max(record["effective"]["from"] for record in records)
    return {"status": "ACTIVE", "precedence": ranks.pop(), "effective_from": effective_from,
            "documents": identifiers}


def requires_metadata_as_of(rules: list[dict[str, Any]], snapshot: dict[str, Any]) -> bool:
    clauses = {clause["clause_id"]: clause for clause in snapshot["clauses"]}
    documents = {document["document_id"]: document for document in snapshot["documents"]}
    return any(documents[clauses[source["clause"]]["document_id"]].get("metadata") is not None
               for rule in rules for source in rule["source"])


class SymbolicPolicy:
    """Own the variables and solver context for a single request."""

    def __init__(self, ontology: dict[str, Any]) -> None:
        self.ontology = ontology
        self.context = z3.Context()
        self.variables: dict[str, Any] = {}
        self.domain: list[Any] = []
        constructors = {"integer": z3.Int, "number": z3.Real, "boolean": z3.Bool,
                        "string": z3.String, "enum": z3.String}
        for name, definition in sorted(ontology.items()):
            variable = constructors[definition["type"]](name, ctx=self.context)
            self.variables[name] = variable
            if definition["type"] == "enum":
                self.domain.append(z3.Or([variable == value for value in definition["values"]]))
            if "minimum" in definition:
                self.domain.append(variable >= self.literal(name, definition["minimum"]))
            if "maximum" in definition:
                self.domain.append(variable <= self.literal(name, definition["maximum"]))

    def literal(self, name: str, value: Any) -> Any:
        if self.ontology[name]["type"] == "number":
            return z3.RealVal(str(value), ctx=self.context)
        return value

    def predicate(self, rule: dict[str, Any]) -> Any:
        terms: list[Any] = []
        for name, values in sorted(rule.get("applies_to", {}).items()):
            terms.append(z3.Or([self.variables[name] == self.literal(name, value) for value in values]))
        for condition in rule["conditions"]:
            name, operator, value = condition["var"], condition["op"], condition["value"]
            variable = self.variables[name]
            if operator == "in":
                terms.append(z3.Or([variable == self.literal(name, item) for item in value]))
                continue
            value = self.literal(name, value)
            terms.append({"==": lambda: variable == value, "!=": lambda: variable != value,
                          "<": lambda: variable < value, "<=": lambda: variable <= value,
                          ">": lambda: variable > value, ">=": lambda: variable >= value}[operator]())
        return z3.And(terms) if terms else z3.BoolVal(True, ctx=self.context)

    def context_terms(self, context: dict[str, Any]) -> list[Any]:
        return [self.variables[name] == self.literal(name, value) for name, value in sorted(context.items())]

    def check(self, *constraints: Any) -> tuple[Any, Any | None]:
        solver = z3.Solver(ctx=self.context)
        solver.set(rlimit=100_000)
        solver.add(*self.domain, *constraints)
        status = solver.check()
        return status, solver.model() if status == z3.sat else None
