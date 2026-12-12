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
    clause_by_id = {clause["clause_id"]: clause for clause in clauses}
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

    coverage_reviews = {item["clause_id"]: item for item in rule_set.get("source_coverage_reviews", [])}
    approved_reviews = 0
    governing_reviews = 0
    non_governing_reviews = 0
    unresolved_reviews = 0
    for clause_id, review in coverage_reviews.items():
        if review["review"]["status"] == "approved" and len(review["review"]["by"]) >= 2:
            approved_reviews += 1
        disposition = review["disposition"]
        if disposition == "GOVERNING":
            governing_reviews += 1
            selected = set(review["rule_ids"])
            clause_start, clause_end = clause_by_id[clause_id]["chars"]
            selected_spans = sorted(
                source["chars"]
                for rule in rule_set["rules"] if rule["rule_id"] in selected
                for source in rule["source"] if source["clause"] == clause_id
            )
            cursor = clause_start
            for span_start, span_end in selected_spans:
                if span_start > cursor:
                    break
                cursor = max(cursor, span_end)
            if cursor < clause_end:
                unresolved_reviews += 1
        elif disposition == "NON_GOVERNING":
            non_governing_reviews += 1
            if not review["rationale"].strip():
                unresolved_reviews += 1
        else:
            unresolved_reviews += 1
    missing_reviews = max(0, len(clauses) - len(coverage_reviews))
    complete_review = (
        missing_reviews == 0 and approved_reviews == len(clauses) and unresolved_reviews == 0
    )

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
        "coverage_review_count": len(coverage_reviews),
        "coverage_review_approved_count": approved_reviews,
        "governing_clause_review_count": governing_reviews,
        "non_governing_clause_review_count": non_governing_reviews,
        "coverage_review_missing_clause_count": missing_reviews,
        "coverage_review_unresolved_count": unresolved_reviews,
        "coverage_review_complete": complete_review,
        "citation_spans_structurally_valid": True,
        "semantic_policy_coverage_verified": False,
    }
