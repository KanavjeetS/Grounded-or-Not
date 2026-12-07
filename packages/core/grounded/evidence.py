"""Deterministic closure over clause-to-rule and rule-to-rule links."""

from collections import defaultdict
from heapq import heappop, heappush

from grounded.policy import validate_rules


def close_evidence(snapshot: dict, rule_set: dict, clause_ids: list[str], action: str | None = None,
                   max_depth: int = 2) -> dict:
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
    unknown = sorted(set(clause_ids) - clauses.keys())
    if unknown:
        raise ValueError("Unknown clause IDs: " + ", ".join(unknown))
    rules = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    if action and not any(rule["action"] == action for rule in rules.values()):
        raise ValueError(f"Unknown policy action: {action}")
    if not clause_ids and not action:
        raise ValueError("At least one seed clause or action is required.")

    roles = defaultdict(set)
    clause_rules = defaultdict(set)
    seed_rules = set()
    for clause_id in clause_ids:
        roles[clause_id].add("primary")
    for rule_id, rule in rules.items():
        for source in rule["source"]:
            clause_rules[source["clause"]].add(rule_id)
            if source["clause"] in clause_ids:
                seed_rules.add(rule_id)

    by_action = defaultdict(set)
    for rule_id, rule in rules.items():
        by_action[rule["action"]].add(rule_id)

    adjacency = defaultdict(list)
    for rule_id, rule in sorted(rules.items()):
        for relation, role in (("exceptions", "exception"), ("overridden_by", "override")):
            for target in sorted(rule[relation]):
                adjacency[rule_id].append((target, role))
                adjacency[target].append((rule_id, "sibling"))
    for edges in adjacency.values():
        edges.sort()

    starting_rules = seed_rules | (by_action[action] if action else set())
    distance = {rule_id: 0 for rule_id in starting_rules}
    for rule_id in sorted(starting_rules - seed_rules):
        for source in rules[rule_id]["source"]:
            if source["clause"] not in clause_ids:
                roles[source["clause"]].add("sibling")
    queue = [(0, rule_id) for rule_id in sorted(starting_rules)]
    expanded_actions = set()
    while queue:
        depth, current = heappop(queue)
        if depth != distance[current]:
            continue
        current_action = rules[current]["action"]
        edges = []
        if current_action not in expanded_actions:
            expanded_actions.add(current_action)
            edges = [(target, "sibling", 0) for target in sorted(by_action[current_action]) if target != current]
        edges.extend((target, role, 1) for target, role in adjacency[current] if depth < max_depth)
        for target, role, cost in edges:
            for source in rules[target]["source"]:
                if role != "sibling" or source["clause"] not in clause_ids or cost:
                    roles[source["clause"]].add(role)
            next_depth = depth + cost
            if next_depth < distance.get(target, max_depth + 1):
                distance[target] = next_depth
                heappush(queue, (next_depth, target))

    truncated = any(
        target not in distance
        for rule_id, depth in distance.items() if depth == max_depth
        for target, _ in adjacency[rule_id]
    )
    evidence = []
    for clause_id in sorted(roles):
        clause = clauses[clause_id]
        item = {
            "clause": clause_id,
            "document": clause["document_id"],
            "chars": clause["chars"],
            "text": clause["text"],
            "roles": sorted(roles[clause_id]),
            "rules": sorted(clause_rules[clause_id] & distance.keys()),
        }
        if "page" in clause:
            item["page"] = clause["page"]
        evidence.append(item)
    return {
        "schema_version": "0.1",
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_status": snapshot["status"],
        "max_depth": max_depth,
        "truncated": truncated,
        "evidence": evidence,
    }
