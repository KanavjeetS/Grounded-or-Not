"""Run a two-query diagnostic for caller-structured permission claims."""

from collections import deque
from functools import lru_cache
from importlib.resources import files
import json
from typing import Any, cast

import z3  # type: ignore[import-untyped]
from jsonschema import Draft202012Validator

from grounded.action_reasoning import analyze_action
from grounded.policy import validate_assumptions, validate_draft_snapshot, validate_rules
from grounded.symbolic import (SymbolicPolicy, is_effective, parse_as_of, requires_metadata_as_of,
                               source_metadata, validate_context)


_INPUT_SCHEMA = {
    "type": "object", "required": ["subject", "action", "object", "conditions"], "additionalProperties": False,
    "properties": {"subject": {"type": "string", "minLength": 1, "pattern": r"\S"},
                   "action": {"type": "string", "minLength": 1, "pattern": r"\S"},
                   "object": {"type": "string", "minLength": 1, "pattern": r"\S"},
                   "conditions": {"type": "array"}}
}
@lru_cache(maxsize=1)
def _registry_schema() -> dict[str, Any]:
    value = json.loads(files("grounded").joinpath("claim-diagnostic.schema.json").read_text(encoding="utf-8"))
    return cast(dict[str, Any], value)


def diagnose_claim(
    snapshot: dict[str, Any],
    rule_set: dict[str, Any],
    claim: dict[str, Any],
    registry: dict[str, Any],
    context: dict[str, Any] | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Classify a structured permission claim against caller-supplied draft rules.

    Results are diagnostic candidates until rule coverage, required facts and
    the natural-language-to-structure mapping have been independently reviewed.
    """
    validate_draft_snapshot(snapshot)
    rule_errors = validate_rules(rule_set, snapshot)
    if rule_errors:
        raise ValueError("Invalid rule set: " + " ".join(rule_errors))
    for name, schema, value in (("claim", _INPUT_SCHEMA, claim), ("registry", _registry_schema(), registry)):
        errors = list(Draft202012Validator(schema).iter_errors(value))
        if errors:
            error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
            raise ValueError(f"Invalid {name} at {'.'.join(map(str, error.absolute_path)) or 'root'}: {error.message}")
    ontology = rule_set["ontology"]
    context = validate_context(ontology, context)
    condition_errors = validate_assumptions(claim["conditions"], ontology)
    if condition_errors:
        raise ValueError("Invalid claim conditions: " + " ".join(condition_errors))
    scope = (claim["subject"], claim["action"], claim["object"])
    relevant = [rule for rule in rule_set["rules"] if (rule["subject"], rule["action"], rule["object"]) == scope]
    if as_of is None and requires_metadata_as_of(relevant, snapshot):
        raise ValueError("An as-of date is required when source documents have effective dates.")
    when = parse_as_of(relevant, as_of)
    active: dict[str, dict[str, Any]] = {}
    unresolved_metadata: list[str] = []
    for rule in relevant:
        if not is_effective(rule, when):
            continue
        metadata = source_metadata(rule, snapshot, when)
        if metadata is not None and metadata["status"] == "OUTSIDE_EFFECTIVE_PERIOD":
            continue
        if metadata is not None and metadata["status"] != "ACTIVE":
            unresolved_metadata.append(rule["rule_id"])
        active[rule["rule_id"]] = rule
    result = {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"], "snapshot_status": snapshot["status"],
              "analysis_scope": "supplied_rules_and_registry", "coverage_verified": False, "registry_review_verified": False,
              "claim": claim, "registry": registry, "as_of": as_of}
    if unresolved_metadata:
        return {**result, "diagnostic_verdict": "ABSTAIN",
                "reason": "Source-document metadata is incomplete or conflicting for active rules.",
                "unresolved_metadata_rules": unresolved_metadata}

    def resolve_references(
        group: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        conditions: list[dict[str, Any]] = []
        segments: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        seen_segments: set[tuple[str, str]] = set()
        for reference in group.get("conditions", []):
            key = (reference["rule_id"], reference["condition_index"])
            rule = active.get(reference["rule_id"])
            if (key in seen or type(reference["condition_index"]) is not int or rule is None or
                rule["kind"] != "PERMISSION" or reference["condition_index"] >= len(rule["conditions"])):
                raise ValueError("Each required condition must uniquely reference a condition of an active permission in scope.")
            seen.add(key)
            conditions.append(rule["conditions"][reference["condition_index"]])
        for reference in group.get("segments", []):
            key = (reference["rule_id"], reference["variable"])
            rule = active.get(reference["rule_id"])
            if key in seen_segments or rule is None or rule["kind"] != "PERMISSION" or reference["variable"] not in rule["applies_to"]:
                raise ValueError("Each required segment must uniquely reference an active permission's segment variable in scope.")
            seen_segments.add(key)
            variable = reference["variable"]
            condition = {"var": variable, "op": "in", "value": rule["applies_to"][variable]}
            for attribute in ("unit", "anchor"):
                if attribute in ontology[variable]:
                    condition[attribute] = ontology[variable][attribute]
            segments.append(condition)
        return conditions, segments

    required_conditions, required_segments = resolve_references(registry)
    should_registry = registry.get("should_mention", {})
    should_conditions, should_segments = resolve_references(should_registry)
    required_condition_keys = {(item["rule_id"], item["condition_index"]) for item in registry["conditions"]}
    required_segment_keys = {(item["rule_id"], item["variable"]) for item in registry.get("segments", [])}
    if required_condition_keys & {(item["rule_id"], item["condition_index"]) for item in should_registry.get("conditions", [])}:
        raise ValueError("A registry condition cannot be both must-mention and should-mention.")
    if required_segment_keys & {(item["rule_id"], item["variable"]) for item in should_registry.get("segments", [])}:
        raise ValueError("A registry segment cannot be both must-mention and should-mention.")
    alternatives: list[list[dict[str, Any]]] = []
    for group in registry.get("alternatives", []):
        conditions, segments = resolve_references(group)
        if not conditions and not segments:
            raise ValueError("Each required-fact alternative must contain a condition or segment.")
        alternatives.append(conditions + segments)
    linked: set[str] = set()
    pending = [identifier for rule in active.values() if rule["kind"] == "PERMISSION"
               for identifier in rule["exceptions"] if identifier in active]
    while pending:
        identifier = pending.pop()
        if identifier in linked:
            continue
        linked.add(identifier)
        pending.extend(target for target in active[identifier]["exceptions"] if target in active)
    if not set(registry["exception_ids"]).issubset(linked & active.keys()):
        raise ValueError("Required exceptions must reference active linked exceptions in scope.")

    exception_children = {
        identifier: [target for target in rule["exceptions"] if target in active]
        for identifier, rule in active.items()
    }
    required_exception_ids = set(registry["exception_ids"])
    nested_roots = sorted({
        child
        for permission in active.values() if permission["kind"] == "PERMISSION"
        for child in exception_children[permission["rule_id"]]
        if exception_children[child]
    })
    nested_paths_by_id: dict[str, list[str]] = {}
    pending_paths = deque((identifier, [identifier]) for identifier in nested_roots)
    while pending_paths:
        identifier, path = pending_paths.popleft()
        if identifier in nested_paths_by_id:
            continue
        nested_paths_by_id[identifier] = path
        pending_paths.extend(
            (child, [*path, child])
            for child in sorted(exception_children[identifier])
            if child not in nested_paths_by_id
        )
    unmapped_nested_ids = sorted(set(nested_paths_by_id) - required_exception_ids)
    if unmapped_nested_ids:
        reported_ids = unmapped_nested_ids[:100]
        return {**result, "diagnostic_verdict": "ABSTAIN",
                "reason": "Claim diagnosis does not yet map nested exception trees: every must-mention exception on each active path must be included.",
                "unmapped_nested_exception_ids": reported_ids,
                "unmapped_nested_exception_paths": [nested_paths_by_id[identifier] for identifier in reported_ids],
                "unmapped_nested_exception_count": len(unmapped_nested_ids),
                "unmapped_nested_exception_paths_truncated": len(unmapped_nested_ids) > len(reported_ids)}
    if nested_roots:
        result["nested_exception_mapping"] = "complete_for_active_paths"

    symbolic = SymbolicPolicy(ontology)
    required_terms: list[Any] = []
    required_term_sources: list[dict[str, Any]] = []
    for reference, condition in zip(registry["conditions"], required_conditions):
        required_terms.append(symbolic.predicate({"conditions": [condition]}))
        required_term_sources.append({"kind": "required_condition", "reference": reference})
    for reference, condition in zip(registry.get("segments", []), required_segments):
        required_terms.append(symbolic.predicate({"conditions": [condition]}))
        required_term_sources.append({"kind": "required_segment", "reference": reference})
    alternative_term: Any | None = (
        z3.Or([symbolic.predicate({"conditions": group}) for group in alternatives])
        if alternatives
        else None
    )
    if alternative_term is not None:
        required_terms.append(alternative_term)
        required_term_sources.append({"kind": "required_alternatives", "references": registry["alternatives"]})
    for identifier in sorted(registry["exception_ids"]):
        required_terms.append(z3.Not(symbolic.predicate(active[identifier])))
        required_term_sources.append({"kind": "required_exception_absence", "rule_id": identifier})
    registry_status, _ = symbolic.check(*required_terms)
    if registry_status == z3.unsat:
        # Remove redundant registry facts one at a time. The solver status says
        # whether deletion-minimality was proven; ontology bounds remain active.
        core_indices = list(range(len(required_terms)))
        minimality_proven = True
        for index in tuple(core_indices):
            candidate_indices = [item for item in core_indices if item != index]
            candidate_status, _ = symbolic.check(*(required_terms[item] for item in candidate_indices))
            if candidate_status == z3.unsat:
                core_indices = candidate_indices
            elif candidate_status == z3.unknown:
                minimality_proven = False
        core_items: list[dict[str, Any]] = []
        core_clauses: set[str] = set()
        for index in core_indices:
            item = required_term_sources[index]
            if item["kind"] == "required_condition":
                rule_ids = [item["reference"]["rule_id"]]
            elif item["kind"] == "required_segment":
                rule_ids = [item["reference"]["rule_id"]]
            elif item["kind"] == "required_alternatives":
                rule_ids = [reference["rule_id"] for group in item["references"]
                            for field in ("conditions", "segments") for reference in group.get(field, [])]
            else:
                rule_ids = [item["rule_id"]]
            source_clauses = sorted({source["clause"] for rule_id in rule_ids
                                     for source in active[rule_id]["source"]})
            core_clauses.update(source_clauses)
            core_items.append({**item, "source_clauses": source_clauses})
        return {**result, "diagnostic_verdict": "ABSTAIN",
                "reason": "Required facts are mutually inconsistent within the ontology.",
                "conflict_core": {"method": "deletion_minimization", "minimality_proven": minimality_proven,
                                  "ontology_constraints_included": True,
                                  "items": core_items, "source_clauses": sorted(core_clauses)}}
    if registry_status == z3.unknown:
        return {**result, "diagnostic_verdict": "ABSTAIN", "reason": "The solver could not validate required facts within its resource limit."}

    first = analyze_action(snapshot, rule_set, *scope, context, as_of, claim["conditions"],
                           favorable_open_exceptions=True, required_exception_ids=registry["exception_ids"])
    result["initial_analysis"] = first
    if first["status"] not in {"ALWAYS_ALLOWED", "ALWAYS_DENIED", "DEPENDS_ON_CONTEXT"}:
        return {**result, "diagnostic_verdict": "ABSTAIN", "reason": first.get("reason", first["status"])}

    base = symbolic.context_terms(context) + [symbolic.predicate({"conditions": claim["conditions"]})]
    base.extend(z3.Not(symbolic.predicate(active[identifier])) for identifier in first["defaulted_exceptions"])
    should_facts: dict[str, list[dict[str, Any]]] = {"conditions": [], "segments": []}
    for field, references, expressions in (
        ("conditions", should_registry.get("conditions", []), should_conditions),
        ("segments", should_registry.get("segments", []), should_segments),
    ):
        for reference, expression in zip(references, expressions):
            status, _ = symbolic.check(*base, z3.Not(symbolic.predicate({"conditions": [expression]})))
            state = "OPEN_OR_UNSATISFIED" if status == z3.sat else "SATISFIED" if status == z3.unsat else "UNRESOLVED"
            should_facts[field].append({**reference, "status": state})
    if any(item["status"] == "UNRESOLVED" for values in should_facts.values() for item in values):
        result["should_mention_facts"] = should_facts
        result["should_mention_analysis_status"] = "INCOMPLETE"
    else:
        result["should_mention_facts"] = should_facts
        result["should_mention_analysis_status"] = "COMPLETE"
    open_conditions: list[dict[str, Any]] = []
    for reference, expression in zip(registry["conditions"], required_terms):
        status, _ = symbolic.check(*base, z3.Not(expression))
        if status == z3.unknown:
            return {**result, "diagnostic_verdict": "ABSTAIN", "reason": "The solver could not check a required condition within its resource limit."}
        if status == z3.sat:
            open_conditions.append(reference)
    open_segments: list[dict[str, Any]] = []
    for reference, expression in zip(registry.get("segments", []), required_terms[len(required_conditions):]):
        status, _ = symbolic.check(*base, z3.Not(expression))
        if status == z3.unknown:
            return {**result, "diagnostic_verdict": "ABSTAIN", "reason": "The solver could not check a required segment within its resource limit."}
        if status == z3.sat:
            open_segments.append(reference)
    open_exceptions: list[dict[str, str]] = []
    for identifier in registry["exception_ids"]:
        expression = symbolic.predicate(active[identifier])
        triggered, _ = symbolic.check(*base, expression)
        untriggered, _ = symbolic.check(*base, z3.Not(expression))
        if triggered == z3.unknown or untriggered == z3.unknown:
            return {**result, "diagnostic_verdict": "ABSTAIN", "reason": "The solver could not check a required exception within its resource limit."}
        if triggered == z3.sat:
            open_exceptions.append({"rule_id": identifier, "state": "open" if untriggered == z3.sat else "triggered"})
    result["open_or_unsatisfied_conditions"] = open_conditions
    result["open_or_unsatisfied_segments"] = open_segments
    result["open_or_triggered_exceptions"] = open_exceptions
    alternatives_open = False
    if alternative_term is not None:
        status, _ = symbolic.check(*base, z3.Not(alternative_term))
        if status == z3.unknown:
            return {**result, "diagnostic_verdict": "ABSTAIN", "reason": "The solver could not check required alternatives within its resource limit."}
        alternatives_open = status == z3.sat
    result["required_alternatives_open_or_unsatisfied"] = alternatives_open
    if first["status"] == "ALWAYS_ALLOWED":
        verdict = "CONDITION_OMITTED" if open_conditions or open_segments or open_exceptions or alternatives_open else "SUPPORTED"
        return {**result, "diagnostic_verdict": verdict}

    absent = sorted(set(registry["exception_ids"]) | set(first["defaulted_exceptions"]))
    second = analyze_action(snapshot, rule_set, *scope, context, as_of, claim["conditions"] + required_conditions + required_segments,
                            favorable_open_exceptions=True, required_exception_ids=registry["exception_ids"],
                            assume_exceptions_absent=absent, assumption_alternatives=alternatives or None)
    result["conditioned_analysis"] = second
    if second["status"] == "ALWAYS_ALLOWED":
        verdict = "CONDITION_OMITTED"
    elif second["status"] in {"ALWAYS_DENIED", "DEPENDS_ON_CONTEXT", "INCONSISTENT_ASSUMPTIONS"}:
        open_nested_exceptions = {
            item["rule_id"] for item in open_exceptions if item["state"] == "open"
        } & required_exception_ids
        verdict = (
            "CONDITION_OMITTED"
            if first["status"] == "DEPENDS_ON_CONTEXT" and open_nested_exceptions
            else "CONTRADICTED"
        )
    else:
        return {**result, "diagnostic_verdict": "ABSTAIN", "reason": second.get("reason", second["status"])}
    return {**result, "diagnostic_verdict": verdict}
