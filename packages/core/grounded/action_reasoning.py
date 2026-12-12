"""Analyze a structured action against a draft permission rule set."""

from typing import Any

import z3  # type: ignore[import-untyped]

from grounded.policy import validate_assumptions, validate_draft_snapshot, validate_rules
from grounded.symbolic import (SymbolicPolicy, is_effective, parse_as_of, requires_metadata_as_of,
                               source_metadata, validate_context)


def analyze_action(snapshot: dict[str, Any], rule_set: dict[str, Any], subject: str, action: str, object_name: str,
                   context: dict[str, Any] | None = None, as_of: str | None = None,
                   assumptions: list[dict[str, Any]] | None = None, *,
                   favorable_open_exceptions: bool = False,
                   required_exception_ids: list[str] | None = None,
                   assume_exceptions_absent: list[str] | None = None,
                   assumption_alternatives: list[list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """Find allowed and denied scenarios under a supplied partial context.

    This is a diagnostic over draft rules, not a verdict on natural-language text.
    Precedence follows explicit overrides, predicate scope, source-document rank,
    then later effective date. Ties, cycles, and exception trees deeper than
    32 stop the analysis instead of being resolved implicitly.
    """
    validate_draft_snapshot(snapshot)
    errors = validate_rules(rule_set, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))
    if not all(isinstance(value, str) and value.strip() for value in (subject, action, object_name)):
        raise ValueError("Subject, action, and object must be nonempty strings.")
    if type(favorable_open_exceptions) is not bool:
        raise ValueError("Favorable-open-exceptions must be a boolean.")
    context = validate_context(rule_set["ontology"], context)
    assumptions = [] if assumptions is None else assumptions
    assumption_errors = validate_assumptions(assumptions, rule_set["ontology"])
    if assumption_errors:
        raise ValueError("Invalid assumptions: " + " ".join(assumption_errors))
    if assumption_alternatives is not None:
        if not isinstance(assumption_alternatives, list) or not assumption_alternatives:
            raise ValueError("Assumption alternatives must be a nonempty array of nonempty condition arrays.")
        for alternative in assumption_alternatives:
            if not isinstance(alternative, list) or not alternative:
                raise ValueError("Assumption alternatives must be a nonempty array of nonempty condition arrays.")
            errors = validate_assumptions(alternative, rule_set["ontology"])
            if errors:
                raise ValueError("Invalid assumption alternatives: " + " ".join(errors))
    relevant = sorted((rule for rule in rule_set["rules"] if
                       (rule["subject"], rule["action"], rule["object"]) == (subject, action, object_name)),
                      key=lambda rule: rule["rule_id"])
    if as_of is None and requires_metadata_as_of(relevant, snapshot):
        raise ValueError("An as-of date is required when source documents have effective dates.")
    when = parse_as_of(relevant, as_of)
    active, metadata_by_rule, unresolved_metadata_rules = [], {}, []
    metadata_trace = []
    for rule in relevant:
        if not is_effective(rule, when):
            continue
        metadata = source_metadata(rule, snapshot, when)
        if metadata is not None:
            metadata_by_rule[rule["rule_id"]] = metadata
            metadata_trace.append({"rule_id": rule["rule_id"], **metadata})
            if metadata["status"] == "OUTSIDE_EFFECTIVE_PERIOD":
                continue
            if metadata["status"] != "ACTIVE":
                unresolved_metadata_rules.append(rule["rule_id"])
                continue
        active.append(rule)
    clauses = {clause["clause_id"]: clause for clause in snapshot["clauses"]}
    documents = {document["document_id"]: document["text"] for document in snapshot["documents"]}
    sources = []
    for rule in active:
        for source in sorted(rule["source"], key=lambda item: (item["clause"], item["chars"])):
            clause = clauses[source["clause"]]
            start, end = source["chars"]
            sources.append({"rule_id": rule["rule_id"], "kind": rule["kind"], "clause": source["clause"],
                            "document": clause["document_id"], "chars": source["chars"],
                            "text": documents[clause["document_id"]][start:end]})
            if "page" in clause:
                sources[-1]["page"] = clause["page"]
            if "source_path" in clause:
                sources[-1]["source_path"] = clause["source_path"]
            if "source_regions" in clause:
                sources[-1]["source_regions"] = clause["source_regions"]
    result = {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"], "snapshot_status": snapshot["status"],
              "analysis_scope": "supplied_rules", "coverage_verified": False,
              "subject": subject, "action": action, "object": object_name, "as_of": as_of, "assumptions": assumptions,
              "favorable_open_exceptions": favorable_open_exceptions,
              "governing_rules": [rule["rule_id"] for rule in active], "sources": sources}
    if metadata_trace:
        result["source_metadata"] = metadata_trace
    if assumption_alternatives is not None:
        result["assumption_alternatives"] = assumption_alternatives
    if unresolved_metadata_rules:
        return {**result, "status": "UNSUPPORTED_RULESET", "reason": "Source-document metadata is incomplete or conflicting for active rules.",
                "unresolved_metadata_rules": unresolved_metadata_rules}
    symbolic = SymbolicPolicy(rule_set["ontology"])
    context_terms = symbolic.context_terms(context)
    context_terms.append(symbolic.predicate({"conditions": assumptions}))
    if assumption_alternatives is not None:
        context_terms.append(z3.Or([symbolic.predicate({"conditions": alternative}) for alternative in assumption_alternatives]))
    assumption_status, _ = symbolic.check(*context_terms)
    if assumption_status == z3.unsat:
        return {**result, "status": "INCONSISTENT_ASSUMPTIONS", "reason": "Customer context and assumptions cannot both hold within the ontology."}
    if assumption_status == z3.unknown:
        return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while checking assumptions."}
    if not active:
        return {**result, "status": "UNGOVERNED", "reason": "No active supplied rules match this action."}
    if any(rule["review"]["status"] == "rejected" for rule in active):
        return {**result, "status": "UNSUPPORTED_RULESET", "reason": "Rejected rules must be resolved before action analysis."}
    permissions = [rule for rule in active if rule["kind"] == "PERMISSION"]
    prohibitions = [rule for rule in active if rule["kind"] == "PROHIBITION"]
    if len(permissions) + len(prohibitions) != len(active) or not permissions:
        return {**result, "status": "UNSUPPORTED_RULESET", "reason": "Action analysis requires permission and prohibition rules with at least one permission."}

    all_rules = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    for rule in relevant:
        for target_id in rule["overridden_by"]:
            target = all_rules[target_id]
            if (target["subject"], target["action"], target["object"]) != (subject, action, object_name):
                return {**result, "status": "UNSUPPORTED_RULESET",
                        "reason": "An explicit override must target a rule with the same action scope."}
    expressions = {rule["rule_id"]: symbolic.predicate(rule) for rule in active}
    segment_expressions = {
        rule["rule_id"]: symbolic.predicate({"conditions": [], "applies_to": rule.get("applies_to", {})})
        for rule in active
    }
    active_ids = set(expressions)
    exception_children: dict[str, list[str]] = {identifier: [] for identifier in active_ids}
    for rule in active:
        for target_id in rule["exceptions"]:
            exception = all_rules[target_id]
            if ((exception["subject"], exception["action"], exception["object"]) != (subject, action, object_name) or
                exception["kind"] == rule["kind"]):
                return {**result, "status": "UNSUPPORTED_RULESET",
                        "reason": "Exception edges must connect opposite rule kinds with the same action scope."}
            if target_id in active_ids:
                exception_children[rule["rule_id"]].append(target_id)

    colors: dict[str, int] = {}
    exception_depths: dict[str, int] = {}
    cycle_found = False
    depth_exceeded = False

    def measure_exception_depth(identifier: str, depth: int) -> int:
        nonlocal cycle_found, depth_exceeded
        if depth > 32:
            depth_exceeded = True
            return 0
        if colors.get(identifier) == 1:
            cycle_found = True
            return 0
        if colors.get(identifier) == 2:
            depth_exceeded = depth_exceeded or depth + exception_depths[identifier] > 32
            return exception_depths[identifier]
        colors[identifier] = 1
        maximum = 0
        for target_id in exception_children[identifier]:
            maximum = max(maximum, 1 + measure_exception_depth(target_id, depth + 1))
        colors[identifier] = 2
        exception_depths[identifier] = maximum
        return maximum

    for identifier in sorted(active_ids):
        measure_exception_depth(identifier, 1)
    if cycle_found:
        return {**result, "status": "UNSUPPORTED_RULESET", "reason": "The active exception graph contains a cycle."}
    if depth_exceeded:
        return {**result, "status": "UNSUPPORTED_RULESET", "reason": "The active exception graph exceeds the depth limit of 32."}

    direct_exceptions = {target for permission in permissions for target in exception_children[permission["rule_id"]]}
    linked_exceptions: set[str] = set()
    pending = list(direct_exceptions)
    while pending:
        identifier = pending.pop()
        if identifier in linked_exceptions:
            continue
        linked_exceptions.add(identifier)
        pending.extend(exception_children[identifier])

    def build_effective_expressions(base: dict[str, Any]) -> dict[str, Any]:
        cache: dict[str, Any] = {}

        def build(identifier: str) -> Any:
            if identifier not in cache:
                children = [build(target) for target in exception_children[identifier]]
                cache[identifier] = (z3.And(base[identifier], z3.Not(z3.Or(children)))
                                     if children else base[identifier])
            return cache[identifier]

        for identifier in sorted(active_ids):
            build(identifier)
        return cache

    raw_effective_expressions = build_effective_expressions(expressions)
    result["exception_tree_depth"] = max(
        (1 + exception_depths[identifier] for identifier in direct_exceptions), default=0
    )
    required = [] if required_exception_ids is None else required_exception_ids
    absent = [] if assume_exceptions_absent is None else assume_exceptions_absent
    for name, identifiers in (("required exceptions", required), ("assumed absent exceptions", absent)):
        if (not isinstance(identifiers, list) or any(not isinstance(item, str) for item in identifiers) or
            len(identifiers) != len(set(identifiers)) or not set(identifiers).issubset(linked_exceptions)):
            raise ValueError(f"Invalid {name}: each ID must refer to a distinct active linked exception.")
    result["required_exceptions"] = sorted(required)
    context_terms.extend(z3.Not(raw_effective_expressions[identifier]) for identifier in sorted(absent))
    absent_status, _ = symbolic.check(*context_terms)
    if absent_status == z3.unsat:
        return {**result, "status": "INCONSISTENT_ASSUMPTIONS", "reason": "The supplied facts conflict with an assumed absent exception."}
    if absent_status == z3.unknown:
        return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while checking exceptions."}
    defaulted = []
    if favorable_open_exceptions:
        mentioned_variables = {condition["var"] for condition in assumptions}
        mentioned_variables.update(condition["var"] for alternative in (assumption_alternatives or []) for condition in alternative)
        parent_ids: dict[str, list[str]] = {identifier: [] for identifier in active_ids}
        for source, targets in exception_children.items():
            for target in targets:
                parent_ids[target].append(source)
        protected = set(required)
        pending_required = list(required)
        while pending_required:
            child = pending_required.pop()
            for parent in parent_ids[child]:
                if parent not in protected:
                    protected.add(parent)
                    pending_required.append(parent)
        for identifier in sorted(direct_exceptions - protected - set(absent)):
            exception = all_rules[identifier]
            exception_variables = set(exception.get("applies_to", {})) | {condition["var"] for condition in exception["conditions"]}
            if exception_variables & mentioned_variables:
                continue
            triggered, _ = symbolic.check(*context_terms, raw_effective_expressions[identifier])
            untriggered, _ = symbolic.check(*context_terms, z3.Not(raw_effective_expressions[identifier]))
            if triggered == z3.unknown or untriggered == z3.unknown:
                return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while checking an open exception."}
            if triggered == z3.sat and untriggered == z3.sat:
                defaulted.append(identifier)
        context_terms.extend(z3.Not(raw_effective_expressions[identifier]) for identifier in defaulted)
        default_status, _ = symbolic.check(*context_terms)
        if default_status == z3.unsat:
            return {**result, "status": "INCONSISTENT_DEFAULTS", "reason": "Open exceptions have no jointly favorable scenario."}
        if default_status == z3.unknown:
            return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while checking exception defaults."}
    result["defaulted_exceptions"] = defaulted
    result["assumed_absent_exceptions"] = sorted(absent)
    relevant_variables = set(context)
    relevant_variables.update(condition["var"] for condition in assumptions)
    relevant_variables.update(condition["var"] for alternative in (assumption_alternatives or []) for condition in alternative)
    for rule in active:
        relevant_variables.update(rule.get("applies_to", {}))
        relevant_variables.update(condition["var"] for condition in rule["conditions"])

    def scenario(model: Any) -> dict[str, Any]:
        facts: dict[str, Any] = {}
        for name in sorted(relevant_variables):
            value = model.eval(symbolic.variables[name], model_completion=True)
            kind = rule_set["ontology"][name]["type"]
            if kind == "boolean":
                facts[name] = z3.is_true(value)
            elif kind == "integer":
                facts[name] = value.as_long()
            elif kind == "number":
                fraction = value.as_fraction()
                facts[name] = fraction.numerator if fraction.denominator == 1 else str(fraction)
            else:
                facts[name] = value.as_string()
        effective = build_effective_expressions(expressions)
        matching = [rule["rule_id"] for rule in active
                    if z3.is_true(model.eval(effective[rule["rule_id"]], model_completion=True))]
        blocked = sorted({target for rule in permissions
                          if z3.is_true(model.eval(expressions[rule["rule_id"]], model_completion=True))
                          for target in exception_children[rule["rule_id"]]
                          if z3.is_true(model.eval(effective[target], model_completion=True))})
        return {"facts": facts, "matching_rules": matching, "blocking_exceptions": blocked}

    conflict_resolutions = []
    suppressed_by_resolution: dict[str, list[Any]] = {rule_id: [] for rule_id in active_ids}
    for permission in permissions:
        for prohibition in prohibitions:
            permission_overridden = prohibition["rule_id"] in permission["overridden_by"]
            prohibition_overridden = permission["rule_id"] in prohibition["overridden_by"]
            if ((prohibition["rule_id"] in permission["exceptions"] or
                 permission["rule_id"] in prohibition["exceptions"]) and
                not permission_overridden and not prohibition_overridden):
                continue
            status, _ = symbolic.check(*context_terms, expressions[permission["rule_id"]], expressions[prohibition["rule_id"]])
            if status == z3.unknown:
                return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while checking precedence."}
            if status == z3.sat:
                permission_outside_prohibition, _ = symbolic.check(
                    segment_expressions[permission["rule_id"]],
                    z3.Not(segment_expressions[prohibition["rule_id"]]))
                prohibition_outside_permission, _ = symbolic.check(
                    segment_expressions[prohibition["rule_id"]],
                    z3.Not(segment_expressions[permission["rule_id"]]))
                if permission_outside_prohibition == z3.unknown or prohibition_outside_permission == z3.unknown:
                    return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while comparing rule specificity."}
                if permission_outside_prohibition == z3.unsat and prohibition_outside_permission == z3.sat:
                    higher, lower, resolution_basis = permission, prohibition, "RULE_SCOPE_SPECIFICITY"
                elif prohibition_outside_permission == z3.unsat and permission_outside_prohibition == z3.sat:
                    higher, lower, resolution_basis = prohibition, permission, "RULE_SCOPE_SPECIFICITY"
                else:
                    higher = lower = resolution_basis = None
                if permission_overridden and prohibition_overridden:
                    return {**result, "status": "AMBIGUOUS",
                            "reason": "Active rules contain a cycle in explicit override precedence.",
                            "conflicting_rules": sorted([permission["rule_id"], prohibition["rule_id"]])}
                if permission_overridden:
                    higher, lower, resolution_basis = prohibition, permission, "EXPLICIT_OVERRIDE"
                elif prohibition_overridden:
                    higher, lower, resolution_basis = permission, prohibition, "EXPLICIT_OVERRIDE"
                permission_metadata = metadata_by_rule.get(permission["rule_id"])
                prohibition_metadata = metadata_by_rule.get(prohibition["rule_id"])
                if higher is None and (permission_metadata and prohibition_metadata and
                    permission_metadata["precedence"] is not None and prohibition_metadata["precedence"] is not None and
                    permission_metadata["precedence"] != prohibition_metadata["precedence"]):
                    higher, lower = ((permission, prohibition) if permission_metadata["precedence"] > prohibition_metadata["precedence"]
                                     else (prohibition, permission))
                    resolution_basis = "DOCUMENT_PRECEDENCE"
                if higher is None:
                    permission_start = (permission.get("effective", {}).get("from") or
                                        (permission_metadata or {}).get("effective_from"))
                    prohibition_start = (prohibition.get("effective", {}).get("from") or
                                         (prohibition_metadata or {}).get("effective_from"))
                    if (permission_start is not None and prohibition_start is not None and
                        permission_start != prohibition_start):
                        higher, lower = ((permission, prohibition) if permission_start > prohibition_start
                                         else (prohibition, permission))
                        resolution_basis = "LATER_EFFECTIVE_DATE"
                if higher is not None:
                    suppressed_by_resolution[lower["rule_id"]].append(z3.Not(expressions[higher["rule_id"]]))
                    conflict_resolutions.append({"higher_precedence_rule": higher["rule_id"],
                                                 "lower_precedence_rule": lower["rule_id"],
                                                 "resolution_basis": resolution_basis,
                                                 "higher_precedence": (metadata_by_rule[higher["rule_id"]]["precedence"]
                                                                       if resolution_basis == "DOCUMENT_PRECEDENCE" else None),
                                                 "lower_precedence": (metadata_by_rule[lower["rule_id"]]["precedence"]
                                                                      if resolution_basis == "DOCUMENT_PRECEDENCE" else None)})

    expressions = {rule_id: z3.And([base, *suppressed_by_resolution[rule_id]])
                   for rule_id, base in expressions.items()}
    if conflict_resolutions:
        result["rule_conflict_resolutions"] = sorted(conflict_resolutions,
            key=lambda item: (item["higher_precedence_rule"], item["lower_precedence_rule"]))
        priority_graph: dict[str, set[str]] = {rule_id: set() for rule_id in active_ids}
        for item in conflict_resolutions:
            priority_graph[item["higher_precedence_rule"]].add(item["lower_precedence_rule"])
        visiting: set[str] = set()
        visited: set[str] = set()
        cycle: set[str] = set()

        def visit(rule_id: str, path: list[str]) -> None:
            if rule_id in visiting:
                cycle.update(path[path.index(rule_id):])
                return
            if rule_id in visited:
                return
            visiting.add(rule_id)
            for target in sorted(priority_graph[rule_id]):
                visit(target, path + [target])
            visiting.remove(rule_id)
            visited.add(rule_id)

        for rule_id in sorted(priority_graph):
            visit(rule_id, [rule_id])
        if cycle:
            return {**result, "status": "AMBIGUOUS", "reason": "Active rule scope and document precedence form a cycle.",
                    "conflicting_rules": sorted(cycle)}
    for permission in permissions:
        for prohibition in prohibitions:
            if (prohibition["rule_id"] in permission["exceptions"] or
                permission["rule_id"] in prohibition["exceptions"]):
                continue
            status, model = symbolic.check(*context_terms, expressions[permission["rule_id"]], expressions[prohibition["rule_id"]])
            if status == z3.unknown:
                return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit while checking precedence."}
            if status == z3.sat:
                return {**result, "status": "AMBIGUOUS", "reason": "Overlapping permission and prohibition lack explicit precedence.",
                        "conflicting_rules": [permission["rule_id"], prohibition["rule_id"]], "example": scenario(model)}

    effective_expressions = build_effective_expressions(expressions)
    allowed = z3.Or([effective_expressions[permission["rule_id"]] for permission in permissions])
    allow_status, allow_model = symbolic.check(*context_terms, allowed)
    deny_status, deny_model = symbolic.check(*context_terms, z3.Not(allowed))
    if allow_status == z3.unknown or deny_status == z3.unknown:
        return {**result, "status": "UNKNOWN", "reason": "The solver reached its resource limit."}
    if allow_status == z3.sat and deny_status == z3.sat:
        status = "DEPENDS_ON_CONTEXT"
    elif allow_status == z3.sat:
        status = "ALWAYS_ALLOWED"
    else:
        status = "ALWAYS_DENIED"
    return {**result, "status": status,
            "allowed_example": scenario(allow_model) if allow_model is not None else None,
            "denied_example": scenario(deny_model) if deny_model is not None else None}
