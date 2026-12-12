"""Inventory source-text spans cited by structured policy rules."""

from typing import Any

from grounded.policy import validate_draft_snapshot, validate_rules

_MAX_REPORTED_CLAUSES = 200


def review_source_citations(snapshot: dict[str, Any], rule_set: dict[str, Any]) -> dict[str, Any]:
    """Report clause citation gaps without inferring semantic policy coverage."""
    validate_draft_snapshot(snapshot)
    errors = validate_rules(rule_set, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))

    clauses = snapshot["clauses"]
    cited: dict[str, list[tuple[int, int, str]]] = {clause["clause_id"]: [] for clause in clauses}
    for rule in rule_set["rules"]:
        for source in rule["source"]:
            start, end = source["chars"]
            cited[source["clause"]].append((start, end, rule["rule_id"]))

    fully_cited_count = 0
    partially_cited: list[str] = []
    uncited: list[str] = []
    for clause in clauses:
        clause_id = clause["clause_id"]
        start, end = clause["chars"]
        spans = sorted(cited[clause_id])
        if not spans:
            uncited.append(clause_id)
            continue
        cursor = start
        complete = True
        for citation_start, citation_end, _ in spans:
            if citation_start > cursor:
                complete = False
            cursor = max(cursor, citation_end)
        if cursor < end:
            complete = False
        if complete:
            fully_cited_count += 1
        else:
            partially_cited.append(clause_id)

    return {
        "schema_version": "0.1",
        "method": "rule_source_span_intersection",
        "source_clause_count": len(clauses),
        "fully_cited_clause_count": fully_cited_count,
        "partially_cited_clause_count": len(partially_cited),
        "uncited_clause_count": len(uncited),
        "partially_cited_clause_ids": partially_cited[:_MAX_REPORTED_CLAUSES],
        "partially_cited_clause_ids_truncated": len(partially_cited) > _MAX_REPORTED_CLAUSES,
        "uncited_clause_ids": uncited[:_MAX_REPORTED_CLAUSES],
        "uncited_clause_ids_truncated": len(uncited) > _MAX_REPORTED_CLAUSES,
        "citation_spans_structurally_valid": True,
        "semantic_policy_coverage_verified": False,
    }
