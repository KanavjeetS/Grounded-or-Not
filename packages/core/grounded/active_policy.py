"""Trusted active-policy resolution shared by API and MCP guardrails."""

from datetime import datetime, timezone
import re
from pathlib import Path
from typing import Any

from grounded.contracts import ActiveGuardrailRequest, validate_report
from grounded.claim_binding import normalize_bound_phrase
from grounded.claim_reasoning import diagnose_claim
from grounded.policy_store import resolve_publication_at
from grounded.serialization import load_json
from grounded.policy import source_spans_cover_clause, text_paragraphs
from grounded.replay import report_hash
from grounded.verifier import verify
from grounded.telemetry import pipeline_stage

_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_MAX_SIGNED_POLICY_DIAGNOSTICS = 25


def load_tenant_policy_keyring(directory: Path, tenant_id: str) -> dict[str, Any]:
    """Load one trusted public keyring from a tenant-isolated, read-only root."""
    if not _TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise ValueError("Authenticated tenant identity is invalid.")
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Trusted policy keyring root must be an absolute, non-symlink directory.")
    root = directory.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Trusted policy keyring root must be a directory.")
    tenant_directory = root / tenant_id
    if tenant_directory.is_symlink() or not tenant_directory.is_dir():
        raise FileNotFoundError("No tenant-scoped trusted policy keyring is configured.")
    tenant_root = tenant_directory.resolve(strict=True)
    if not tenant_root.is_relative_to(root):
        raise ValueError("Tenant keyring directory resolves outside its configured root.")
    keyring_path = tenant_root / "keyring.json"
    if not keyring_path.is_file():
        raise FileNotFoundError("No tenant-scoped trusted policy keyring is configured.")
    resolved_path = keyring_path.resolve(strict=True)
    if not resolved_path.is_relative_to(root):
        raise ValueError("Tenant keyring file resolves outside its configured directory.")
    relative_parts = resolved_path.relative_to(root).parts
    if len(relative_parts) < 2 or relative_parts[-2:] != (tenant_id, "keyring.json"):
        raise ValueError("Tenant keyring file does not resolve to the authenticated tenant's keyring.")
    keyring = load_json(resolved_path.read_bytes())
    if not isinstance(keyring, dict):
        raise ValueError("Trusted tenant keyring must be a JSON object.")
    return keyring


def verify_active_publication(
    policy_root: Path,
    keyring: dict[str, Any],
    answer: str,
    question: str = "",
    *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, str]] | None = None,
    use_tier_a: bool = False,
    resolved_at: str | None = None,
) -> dict[str, Any]:
    """Resolve and verify the signed publication active at a UTC instant (now by default)."""
    timestamp = resolved_at or datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    with pipeline_stage("grounded.policy.resolve_active", {"grounded.policy.signed": True}):
        resolved = resolve_publication_at(policy_root, timestamp, keyring)
    verified = verify_resolved_publication(
        resolved, answer, question, customer_context=customer_context,
        conversation=conversation, use_tier_a=use_tier_a,
    )
    with pipeline_stage("grounded.policy.signed_diagnostics") as span:
        diagnostics, truncated = diagnose_signed_bound_claims(
            resolved, verified["report"], customer_context,
        )
        if span is not None:
            span.set_attribute("grounded.policy.diagnostic_count", len(diagnostics))
            span.set_attribute("grounded.policy.diagnostics_truncated", truncated)
    verified["policy_diagnostics"] = diagnostics
    verified["policy_diagnostics_truncated"] = truncated
    verified["policy_coverage"] = summarize_signed_binding_coverage(resolved, verified["report"])
    return verified


def summarize_signed_binding_coverage(resolved: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Count exact approved phrase matches without claiming semantic policy coverage."""
    publication = resolved.get("publication")
    if not isinstance(publication, dict) or not isinstance(publication.get("rules"), dict):
        raise ValueError("The active signed publication has no valid rules.")
    bindings = publication["rules"].get("claim_bindings", [])
    answer, claims = report.get("answer"), report.get("claims")
    if not isinstance(bindings, list) or not isinstance(answer, str) or not isinstance(claims, list):
        raise ValueError("The active signed publication or verification report is malformed.")
    by_phrase: dict[str, int] = {}
    for binding in bindings:
        if not isinstance(binding, dict) or not isinstance(binding.get("phrase"), str):
            raise ValueError("The active signed publication contains an invalid claim binding.")
        review = binding.get("review")
        if isinstance(review, dict) and review.get("status") == "approved":
            phrase = normalize_bound_phrase(binding["phrase"])
            by_phrase[phrase] = by_phrase.get(phrase, 0) + 1
    counts = {"uniquely_bound": 0, "ambiguous": 0, "unbound": 0}
    answer_chars = list(answer)
    for claim in claims:
        if not isinstance(claim, dict):
            raise ValueError("The verification report contains an invalid claim.")
        span = claim.get("answer_span")
        if not isinstance(span, list) or len(span) != 2 or any(type(offset) is not int for offset in span):
            raise ValueError("The verification report contains an invalid claim span.")
        matches = by_phrase.get(normalize_bound_phrase("".join(answer_chars[span[0]:span[1]])), 0)
        counts["uniquely_bound" if matches == 1 else "ambiguous" if matches > 1 else "unbound"] += 1
    return {
        "schema_version": "0.1",
        "answer_claim_count": len(claims),
        "uniquely_bound_claim_count": counts["uniquely_bound"],
        "ambiguous_binding_claim_count": counts["ambiguous"],
        "unbound_claim_count": counts["unbound"],
        "exact_phrase_matching_only": True,
        "policy_coverage_verified": False,
        "source_review": summarize_signed_source_coverage(resolved),
    }


def summarize_signed_source_coverage(resolved: dict[str, Any]) -> dict[str, Any]:
    """Summarize signed clause review completeness without asserting policy semantics."""
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        raise ValueError("The active policy store returned an invalid publication.")
    snapshot, rule_set = publication.get("snapshot"), publication.get("rules")
    approvals = publication.get("approvals")
    if not isinstance(snapshot, dict) or not isinstance(rule_set, dict) or not isinstance(approvals, list):
        raise ValueError("The active signed publication has an invalid coverage review structure.")
    clauses, reviews = snapshot.get("clauses"), rule_set.get("source_coverage_reviews", [])
    rules = rule_set.get("rules")
    if not isinstance(clauses, list) or not isinstance(reviews, list) or not isinstance(rules, list):
        raise ValueError("The active signed publication has an invalid source coverage review.")
    clause_by_id: dict[str, dict[str, Any]] = {}
    for clause in clauses:
        if not isinstance(clause, dict) or not isinstance(clause.get("clause_id"), str):
            raise ValueError("The active signed publication has a malformed clause.")
        clause_by_id[clause["clause_id"]] = clause
    signers = {
        item["reviewer_id"] for item in approvals
        if isinstance(item, dict) and isinstance(item.get("reviewer_id"), str)
    }
    if len(signers) != len(approvals) or len(signers) < 2:
        raise ValueError("The active signed publication has an invalid signer set.")
    reviews_by_clause: dict[str, dict[str, Any]] = {}
    for review in reviews:
        if (not isinstance(review, dict) or not isinstance(review.get("clause_id"), str)
                or not isinstance(review.get("review"), dict)):
            raise ValueError("The active signed publication has a malformed source coverage review.")
        reviews_by_clause[review["clause_id"]] = review
    unresolved = set(clause_by_id) - set(reviews_by_clause)
    governing = 0
    non_governing = 0
    approved = 0
    for clause_id, review in reviews_by_clause.items():
        if clause_id not in clause_by_id:
            unresolved.add(clause_id)
            continue
        record = review["review"]
        reviewer_ids = record.get("by")
        is_approved = (
            record.get("status") == "approved" and isinstance(reviewer_ids, list)
            and len(reviewer_ids) == len(signers) and set(reviewer_ids) == signers
        )
        if is_approved:
            approved += 1
        else:
            unresolved.add(clause_id)
        disposition = review.get("disposition")
        if disposition == "GOVERNING":
            governing += 1
            rule_ids = review.get("rule_ids")
            if (not isinstance(rule_ids, list) or not all(isinstance(item, str) for item in rule_ids)
                    or not source_spans_cover_clause(clause_by_id[clause_id], rules, set(rule_ids))):
                unresolved.add(clause_id)
        elif disposition == "NON_GOVERNING":
            non_governing += 1
            if not isinstance(review.get("rationale"), str) or not review["rationale"].strip():
                unresolved.add(clause_id)
        else:
            unresolved.add(clause_id)
    unresolved_ids = sorted(unresolved)
    return {
        "schema_version": "0.1",
        "complete": not unresolved_ids and approved == len(clause_by_id),
        "source_clause_count": len(clause_by_id),
        "reviewed_clause_count": len(reviews_by_clause),
        "approved_clause_count": approved,
        "governing_clause_count": governing,
        "non_governing_clause_count": non_governing,
        "unresolved_clause_count": len(unresolved_ids),
        "unresolved_clause_ids": unresolved_ids[:100],
        "unresolved_clause_ids_truncated": len(unresolved_ids) > 100,
        "semantic_policy_coverage_verified": False,
    }


def diagnose_signed_bound_claims(
    resolved: dict[str, Any],
    report: dict[str, Any],
    customer_context: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Run structured diagnostics only for claims with unique approved signed phrase bindings.

    Results remain candidates: they do not alter the verification report or delivery decision
    because complete policy coverage has not been established.
    """
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        raise ValueError("The active policy store returned an invalid publication.")
    snapshot = publication.get("snapshot")
    rule_set = publication.get("rules")
    if not isinstance(snapshot, dict) or not isinstance(rule_set, dict):
        raise ValueError("The active signed publication has no valid snapshot and rules.")
    bindings = rule_set.get("claim_bindings", [])
    if not isinstance(bindings, list):
        raise ValueError("The active signed publication has an invalid claim-binding list.")
    by_phrase: dict[str, list[dict[str, Any]]] = {}
    for binding in bindings:
        if not isinstance(binding, dict) or not isinstance(binding.get("phrase"), str):
            raise ValueError("The active signed publication contains an invalid claim binding.")
        review = binding.get("review")
        if isinstance(review, dict) and review.get("status") == "approved":
            by_phrase.setdefault(normalize_bound_phrase(binding["phrase"]), []).append(binding)

    answer = report.get("answer")
    claims = report.get("claims")
    if not isinstance(answer, str) or not isinstance(claims, list):
        raise ValueError("The verification report is missing answer claims.")
    answer_chars = list(answer)
    policy_as_of = resolved.get("resolved_at")
    if not isinstance(policy_as_of, str) or len(policy_as_of) < 10:
        raise ValueError("The active policy resolution timestamp is invalid.")
    diagnostics: list[dict[str, Any]] = []
    truncated = False
    for claim in claims:
        if not isinstance(claim, dict):
            raise ValueError("The verification report contains an invalid claim.")
        span = claim.get("answer_span")
        if not isinstance(span, list) or len(span) != 2 or any(type(offset) is not int for offset in span):
            raise ValueError("The verification report contains an invalid claim span.")
        start, end = span
        phrase = "".join(answer_chars[start:end])
        matches = by_phrase.get(normalize_bound_phrase(phrase), [])
        if len(matches) != 1:
            continue
        if len(diagnostics) >= _MAX_SIGNED_POLICY_DIAGNOSTICS:
            truncated = True
            continue
        binding = matches[0]
        try:
            structured = diagnose_claim(
                snapshot, rule_set, binding["claim"], binding["registry"], customer_context, policy_as_of[:10],
            )
        except (ValueError, TypeError):
            structured = {
                "diagnostic_verdict": "ABSTAIN",
                "reason": "The signed structured policy candidate could not be evaluated with the supplied context.",
            }
        diagnostics.append({
            "claim_id": claim.get("claim_id"),
            "diagnostic_status": "VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE",
            "answer_verdict": "NEEDS_REVIEW",
            "binding": {
                "binding_id": binding["binding_id"], "phrase": binding["phrase"],
                "reviewer_ids": binding["review"]["by"],
            },
            "claim_diagnostic": structured,
            "phrase_binding_verified": True,
            "binding_review_record_signed": True,
            "reviewer_identities_authenticated": False,
            "policy_coverage_verified": False,
        })
    return diagnostics, truncated


def verify_resolved_publication(
    resolved: dict[str, Any],
    answer: str,
    question: str = "",
    *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, str]] | None = None,
    use_tier_a: bool = False,
) -> dict[str, Any]:
    """Verify an already signature-checked publication resolution."""
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        raise ValueError("The active policy store returned an invalid publication.")
    snapshot = publication.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("clauses"), list):
        raise ValueError("The active signed publication has no valid clause list.")
    documents: list[str] = []
    policy_clause_ids: list[str] = []
    for clause in snapshot["clauses"]:
        if not isinstance(clause, dict) or not isinstance(clause.get("text"), str) or not clause["text"].strip():
            raise ValueError("The active signed publication contains a malformed clause.")
        clause_id = clause.get("clause_id")
        if not isinstance(clause_id, str) or not clause_id.strip():
            raise ValueError("The active signed publication contains a clause without a stable ID.")
        paragraphs = text_paragraphs(clause["text"])
        if not paragraphs:
            raise ValueError("The active signed publication contains an empty clause.")
        for paragraph in paragraphs:
            documents.append(paragraph["text"])
            policy_clause_ids.append(clause_id)
    if not documents:
        raise ValueError("The active signed publication contains no policy clauses.")
    with pipeline_stage("grounded.verification.signed_policy", {
        "grounded.policy.signature_checked": True,
        "grounded.verifier.tier_a_enabled": use_tier_a,
    }) as span:
        report = validate_report(verify(
            answer, "\n\n".join(documents), question,
            customer_context=customer_context, conversation=conversation, use_tier_a=use_tier_a,
            policy_clause_ids=policy_clause_ids,
        )).model_dump(mode="json")
        if span is not None:
            span.set_attribute("grounded.verifier.claim_count", len(report["claims"]))
            span.set_attribute("grounded.verifier.answer_verdict", report["answer_verdict"])
    publication_hash = publication.get("publication_hash")
    snapshot_id = snapshot.get("snapshot_id")
    if not isinstance(publication_hash, str) or not isinstance(snapshot_id, str):
        raise ValueError("The active signed publication is missing its identity fields.")
    return {
        "schema_version": "0.1",
        "resolved_at": resolved.get("resolved_at"),
        "publication_hash": publication_hash,
        "snapshot_id": snapshot_id,
        "report": report,
    }


def replay_resolved_publication(
    report: dict[str, Any],
    resolved: dict[str, Any],
    answer: str,
    question: str = "",
    *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, str]] | None = None,
    use_tier_a: bool | None = None,
) -> dict[str, Any]:
    """Re-run a report using the historically resolved, signature-checked publication."""
    report = validate_report(report).model_dump(mode="json")
    inputs = ActiveGuardrailRequest.model_validate({
        "answer": answer, "question": question, "customer_context": customer_context,
        "conversation": conversation, "use_tier_a_decomposer": use_tier_a,
    })
    expected = report.get("provenance", {}).get("report_hash") if isinstance(report, dict) else None
    if not isinstance(expected, str) or report_hash(report) != expected:
        raise ValueError("Report hash is missing or does not match its content.")
    from grounded.verifier import PIPELINE_VERSION

    if report.get("provenance", {}).get("pipeline") != PIPELINE_VERSION:
        raise RuntimeError("The report's pipeline version is unavailable in this installation.")
    models = report.get("provenance", {}).get("models")
    replay_tier_a = ("tier_a_decomposer" in models if isinstance(models, dict) else False)
    if use_tier_a is not None and use_tier_a != replay_tier_a:
        raise ValueError("Replay request parser mode does not match the report provenance.")
    verified = verify_resolved_publication(
        resolved, inputs.answer, inputs.question, customer_context=inputs.customer_context,
        conversation=([turn.model_dump() for turn in inputs.conversation]
                      if inputs.conversation else None),
        use_tier_a=replay_tier_a,
    )
    actual = verified["report"]["provenance"]["report_hash"]
    return {
        "schema_version": "0.1", "expected_hash": expected, "actual_hash": actual,
        "matched": expected == actual, "pipeline": PIPELINE_VERSION,
        "scope": "historical_signed_publication", "degraded": report["provenance"]["degraded"],
        "replica_guarantee_verified": False,
        "resolved_at": verified["resolved_at"], "publication_hash": verified["publication_hash"],
        "snapshot_id": verified["snapshot_id"],
    }
