"""Inventory source-text spans cited by structured policy rules."""

from typing import Any

from grounded.policy import source_spans_cover_clause, validate_draft_snapshot, validate_rules

_MAX_REPORTED_CLAUSES = 200


def summarize_source_coverage_reviews(
    snapshot: dict[str, Any], rule_set: dict[str, Any], *, required_reviewer_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Summarize clause dispositions; optionally require the exact publication signer set."""
    clauses = snapshot["clauses"]
    clause_by_id = {clause["clause_id"]: clause for clause in clauses}
    reviews = {item["clause_id"]: item for item in rule_set.get("source_coverage_reviews", [])}
    approved_reviews = 0
    governing_reviews = 0
    non_governing_reviews = 0
    unresolved_ids: set[str] = set()
    for clause_id, review in reviews.items():
        if clause_id not in clause_by_id:
            unresolved_ids.add(clause_id)
            continue
        reviewer_ids = review["review"]["by"]
        approved = review["review"]["status"] == "approved" and len(reviewer_ids) >= 2
        if required_reviewer_ids is not None:
            approved = approved and len(reviewer_ids) == len(required_reviewer_ids) and set(reviewer_ids) == required_reviewer_ids
        if approved:
            approved_reviews += 1
        else:
            unresolved_ids.add(clause_id)
        disposition = review["disposition"]
        if disposition == "GOVERNING":
            governing_reviews += 1
            if not source_spans_cover_clause(clause_by_id[clause_id], rule_set["rules"], set(review["rule_ids"])):
                unresolved_ids.add(clause_id)
        elif disposition == "NON_GOVERNING":
            non_governing_reviews += 1
            if not review["rationale"].strip():
                unresolved_ids.add(clause_id)
        else:
            unresolved_ids.add(clause_id)

    missing_ids = sorted(set(clause_by_id) - set(reviews))
    unresolved_list = sorted(unresolved_ids)
    complete = (
        not missing_ids and not unresolved_ids and approved_reviews == len(clause_by_id)
    )
    return {
        "source_clause_count": len(clauses),
        "review_count": len(reviews),
        "approved_count": approved_reviews,
        "governing_count": governing_reviews,
        "non_governing_count": non_governing_reviews,
        "missing_count": len(missing_ids),
        "missing_clause_ids": missing_ids[:_MAX_REPORTED_CLAUSES],
        "missing_clause_ids_truncated": len(missing_ids) > _MAX_REPORTED_CLAUSES,
        "unresolved_count": len(unresolved_ids),
        "unresolved_clause_ids": unresolved_list[:_MAX_REPORTED_CLAUSES],
        "unresolved_clause_ids_truncated": len(unresolved_list) > _MAX_REPORTED_CLAUSES,
        "complete": complete,
    }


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

    coverage = summarize_source_coverage_reviews(snapshot, rule_set)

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
        "coverage_review_count": coverage["review_count"],
        "coverage_review_approved_count": coverage["approved_count"],
        "governing_clause_review_count": coverage["governing_count"],
        "non_governing_clause_review_count": coverage["non_governing_count"],
        "coverage_review_missing_clause_count": coverage["missing_count"],
        "coverage_review_unresolved_count": coverage["unresolved_count"],
        "coverage_review_complete": coverage["complete"],
        "coverage_review_missing_clause_ids": coverage["missing_clause_ids"],
        "coverage_review_missing_clause_ids_truncated": coverage["missing_clause_ids_truncated"],
        "coverage_review_unresolved_clause_ids": coverage["unresolved_clause_ids"],
        "coverage_review_unresolved_clause_ids_truncated": coverage["unresolved_clause_ids_truncated"],
        "citation_spans_structurally_valid": True,
        "semantic_policy_coverage_verified": False,
    }
