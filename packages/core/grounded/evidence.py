"""Deterministic closure over clause-to-rule and rule-to-rule links."""

from collections import defaultdict
from heapq import heappop, heappush
from typing import Any

from grounded.policy import validate_rules
from grounded.crossrefs import propose_crossrefs


def close_evidence(
    snapshot: dict[str, Any],
    rule_set: dict[str, Any],
    clause_ids: list[str],
    action: str | None = None,
    max_depth: int = 2,
) -> dict[str, Any]:
    """Return source clauses linked to seed clauses and an optional ontology action.

    Connections include all rules for each reached action and linked exceptions
    and overrides. Same-action expansion does not consume a link depth. The result
    only reflects links present in the proposed rule set.
    """
    if type(max_depth) is not int or max_depth < 0 or max_depth > 10:
        raise ValueError("Closure depth must be an integer between 0 and 10.")
    errors = validate_rules(rule_set, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))

    clauses = {clause["clause_id"]: clause for clause in snapshot["clauses"]}
    source_reviews = {item["clause_id"]: item for item in rule_set.get("source_coverage_reviews", [])}
    unknown = sorted(set(clause_ids) - clauses.keys())
    if unknown:
        raise ValueError("Unknown clause IDs: " + ", ".join(unknown))
    rules = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    if action and not any(rule["action"] == action for rule in rules.values()):
        raise ValueError(f"Unknown policy action: {action}")
    if not clause_ids and not action:
        raise ValueError("At least one seed clause or action is required.")

    roles: defaultdict[str, set[str]] = defaultdict(set)
    clause_rules: defaultdict[str, set[str]] = defaultdict(set)
    for clause_id in clause_ids:
        roles[clause_id].add("primary")
    for rule_id, rule in rules.items():
        for source in rule["source"]:
            clause_rules[source["clause"]].add(rule_id)

    by_action: defaultdict[str, set[str]] = defaultdict(set)
    for rule_id, rule in rules.items():
        by_action[rule["action"]].add(rule_id)

    adjacency: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    for rule_id, rule in sorted(rules.items()):
        for relation, role in (("exceptions", "exception"), ("overridden_by", "override")):
            for target in sorted(rule[relation]):
                adjacency[rule_id].append((target, role))
                adjacency[target].append((rule_id, "sibling"))
    for edges in adjacency.values():
        edges.sort()

    reference_edges, reference_issues = propose_crossrefs(snapshot)
    rule_distance: dict[str, int] = {}
    clause_distance = {clause_id: 0 for clause_id in clause_ids}
    queue: list[tuple[int, str, str]] = [(0, "clause", clause_id) for clause_id in sorted(clause_distance)]
    for rule_id in sorted(by_action[action] if action else set()):
        rule_distance[rule_id] = 0
        heappush(queue, (0, "rule", rule_id))
        for source in rules[rule_id]["source"]:
            if source["clause"] not in clause_ids:
                roles[source["clause"]].add("sibling")
    expanded_actions: set[str] = set()
    while queue:
        depth, kind, current = heappop(queue)
        distance = clause_distance if kind == "clause" else rule_distance
        if depth != distance[current]:
            continue
        if kind == "clause":
            for rule_id in sorted(clause_rules[current]):
                if depth < rule_distance.get(rule_id, max_depth + 1):
                    rule_distance[rule_id] = depth
                    heappush(queue, (depth, "rule", rule_id))
            if depth < max_depth:
                for edge in reference_edges[current]:
                    target = edge["target"]
                    roles[target].add("definition" if edge.get("kind") == "definition" else "cross_reference")
                    if depth + 1 < clause_distance.get(target, max_depth + 1):
                        clause_distance[target] = depth + 1
                        heappush(queue, (depth + 1, "clause", target))
            continue
        for source in rules[current]["source"]:
            target = source["clause"]
            if target not in roles:
                roles[target].add("sibling")
            if depth < clause_distance.get(target, max_depth + 1):
                clause_distance[target] = depth
                heappush(queue, (depth, "clause", target))
        current_action = rules[current]["action"]
        traversal_edges: list[tuple[str, str, int]] = []
        if current_action not in expanded_actions:
            expanded_actions.add(current_action)
            traversal_edges = [(target, "sibling", 0) for target in sorted(by_action[current_action]) if target != current]
        traversal_edges.extend((target, role, 1) for target, role in adjacency[current] if depth < max_depth)
        for target, role, cost in traversal_edges:
            for source in rules[target]["source"]:
                if role != "sibling" or source["clause"] not in clause_ids or cost:
                    roles[source["clause"]].add(role)
            next_depth = depth + cost
            if next_depth < rule_distance.get(target, max_depth + 1):
                rule_distance[target] = next_depth
                heappush(queue, (next_depth, "rule", target))

    truncated = any(
        target not in rule_distance
        for rule_id, depth in rule_distance.items() if depth == max_depth
        for target, _ in adjacency[rule_id]
    ) or any(edge["target"] not in clause_distance
             for clause_id, depth in clause_distance.items() if depth == max_depth
             for edge in reference_edges[clause_id])
    evidence: list[dict[str, Any]] = []
    for clause_id in sorted(roles):
        clause = clauses[clause_id]
        item: dict[str, Any] = {
            "clause": clause_id,
            "document": clause["document_id"],
            "chars": clause["chars"],
            "text": clause["text"],
            "roles": sorted(roles[clause_id]),
            "rules": sorted(clause_rules[clause_id] & rule_distance.keys()),
        }
        if "page" in clause:
            item["page"] = clause["page"]
        if "source_path" in clause:
            item["source_path"] = clause["source_path"]
        if "source_regions" in clause:
            item["source_regions"] = clause["source_regions"]
        coverage_review = source_reviews.get(clause_id)
        if coverage_review is None:
            item["source_coverage_review"] = None
        else:
            disposition = coverage_review["disposition"]
            approval = coverage_review["review"]
            cited_spans = sorted(
                source["chars"]
                for rule in rules.values() if rule["rule_id"] in coverage_review["rule_ids"]
                for source in rule["source"] if source["clause"] == clause_id
            )
            start, end = clause["chars"]
            cursor = start
            for span_start, span_end in cited_spans:
                if span_start > cursor:
                    break
                cursor = max(cursor, span_end)
            disposition_complete = (
                disposition == "GOVERNING" and cursor >= end or
                disposition == "NON_GOVERNING" and bool(coverage_review["rationale"].strip())
            )
            item["source_coverage_review"] = {
                "disposition": disposition,
                "rationale": coverage_review["rationale"],
                "status": approval["status"],
                "reviewers": approval["by"],
                "review_record_complete": (
                    approval["status"] == "approved" and len(approval["by"]) >= 2 and disposition_complete
                ),
            }
        evidence.append(item)
    return {
        "schema_version": "0.1",
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_status": snapshot["status"],
        "max_depth": max_depth,
        "truncated": truncated,
        "reference_analysis": {"method": "explicit_numbered_and_quoted_definition_same_document", "verified": False,
            "links": [{"clause": clause_id, **edge, "followed": clause_distance[clause_id] < max_depth}
                      for clause_id in sorted(clause_distance) for edge in reference_edges[clause_id]],
            "issues": [{"clause": clause_id, **issue} for clause_id in sorted(clause_distance)
                       for issue in reference_issues[clause_id]]},
        "evidence": evidence,
    }
