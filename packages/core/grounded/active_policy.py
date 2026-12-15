"""Trusted active-policy resolution shared by API and MCP guardrails."""

from datetime import datetime, timezone
import re
from pathlib import Path
from typing import Any

from grounded.contracts import ActiveGuardrailRequest, validate_report
from grounded.aggregation import aggregate_answer
from grounded.claim_binding import normalize_bound_phrase
from grounded.claim_reasoning import diagnose_claim
from grounded.policy_store import PostgresPolicyStoreRoot, resolve_publication_at
from grounded.serialization import load_json
from grounded.policy import text_paragraphs
from grounded.replay import report_hash
from grounded.source_citation_review import summarize_source_coverage_reviews
from grounded.symbolic import is_effective, parse_as_of, source_metadata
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
    policy_root: Path | PostgresPolicyStoreRoot,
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
    return verified


def summarize_signed_binding_coverage(
    resolved: dict[str, Any], report: dict[str, Any], diagnostics: list[dict[str, Any]],
) -> dict[str, Any]:
    """Check exact phrase matches and the complete signed-policy verdict gate."""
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
    source_review = summarize_signed_source_coverage(resolved)
    required_mentions, required_registry_verified = _resolved_required_mentions(resolved, diagnostics)
    claim_ids = [claim.get("claim_id") for claim in claims if isinstance(claim, dict)]
    diagnostics_by_claim = {
        item.get("claim_id"): item for item in diagnostics if isinstance(item, dict)
    }
    supported_diagnostic_labels = {"SUPPORTED", "CONDITION_OMITTED", "CONTRADICTED"}
    diagnostics_complete = (
        len(diagnostics_by_claim) == len(claims)
        and set(diagnostics_by_claim) == set(claim_ids)
        and all(item.get("claim_diagnostic", {}).get("diagnostic_verdict") in supported_diagnostic_labels
                for item in diagnostics_by_claim.values())
    )
    verified = (
        bool(claims) and source_review["complete"]
        and counts["uniquely_bound"] == len(claims)
        and counts["ambiguous"] == 0 and counts["unbound"] == 0
        and diagnostics_complete
        and all(_diagnostic_has_evidence(item["claim_diagnostic"]) for item in diagnostics_by_claim.values())
        and required_registry_verified
    )
    return {
        "schema_version": "0.2",
        "answer_claim_count": len(claims),
        "uniquely_bound_claim_count": counts["uniquely_bound"],
        "ambiguous_binding_claim_count": counts["ambiguous"],
        "unbound_claim_count": counts["unbound"],
        "exact_phrase_matching_only": True,
        "required_facts_registry_verified": required_registry_verified,
        "active_required_fact_count": len(required_mentions),
        "policy_coverage_verified": verified,
        "source_review": source_review,
    }


def _diagnostic_analyses(diagnostic: dict[str, Any]) -> list[dict[str, Any]]:
    return [value for key in ("initial_analysis", "conditioned_analysis")
            if isinstance((value := diagnostic.get(key)), dict)]


def _diagnostic_evidence(diagnostic: dict[str, Any]) -> list[dict[str, Any]]:
    sources: dict[tuple[str, int, int], dict[str, Any]] = {}
    for analysis in _diagnostic_analyses(diagnostic):
        for source in analysis.get("sources", []):
            if not isinstance(source, dict):
                continue
            clause, text, chars = source.get("clause"), source.get("text"), source.get("chars")
            if (not isinstance(clause, str) or not isinstance(text, str) or not isinstance(chars, list)
                    or len(chars) != 2 or any(type(offset) is not int for offset in chars)):
                continue
            key = (clause, chars[0], chars[1])
            sources[key] = {"clause": clause, "role": "primary", "text": text, "chars": chars}
    return [sources[key] for key in sorted(sources)]


def _diagnostic_dependencies(
    binding_id: str, binding_phrase: str, diagnostic: dict[str, Any], required_fact_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Capture source references for candidate drift review, without asserting coverage."""
    rules: set[str] = set()
    clauses: set[str] = set()
    for analysis_name in ("initial_analysis", "conditioned_analysis"):
        analysis = diagnostic.get(analysis_name)
        if not isinstance(analysis, dict):
            continue
        for rule_id in analysis.get("governing_rules", []):
            if isinstance(rule_id, str):
                rules.add(rule_id)
        for source in analysis.get("sources", []):
            if not isinstance(source, dict):
                continue
            if isinstance(source.get("rule_id"), str):
                rules.add(source["rule_id"])
            if isinstance(source.get("clause"), str):
                clauses.add(source["clause"])
    conflict = diagnostic.get("conflict_core")
    if isinstance(conflict, dict):
        for clause_id in conflict.get("source_clauses", []):
            if isinstance(clause_id, str):
                clauses.add(clause_id)
        for item in conflict.get("items", []):
            if isinstance(item, dict):
                rule_id = item.get("rule_id")
                if isinstance(rule_id, str):
                    rules.add(rule_id)
                for clause_id in item.get("source_clauses", []):
                    if isinstance(clause_id, str):
                        clauses.add(clause_id)
    return {
        "method": "signed_phrase_diagnostic_dependencies",
        "coverage_verified": False,
        "binding_ids": [binding_id],
        "binding_phrases": [binding_phrase],
        "required_fact_ids": sorted(set(required_fact_ids or [])),
        "rules": sorted(rules),
        "clauses": sorted(clauses),
    }


def _diagnostic_has_evidence(diagnostic: dict[str, Any]) -> bool:
    if not _diagnostic_evidence(diagnostic):
        return False
    if diagnostic.get("diagnostic_verdict") != "CONTRADICTED":
        return True
    for analysis in reversed(_diagnostic_analyses(diagnostic)):
        counterexample = analysis.get("denied_example")
        if isinstance(counterexample, dict) and isinstance(counterexample.get("facts"), dict):
            return True
    return False


def _contains_required_phrase(answer: str, phrase: str) -> bool:
    normalized_answer = normalize_bound_phrase(answer)
    normalized_phrase = normalize_bound_phrase(phrase)
    if not normalized_answer or not normalized_phrase:
        return False
    return re.search(rf"(?<!\w){re.escape(normalized_phrase)}(?!\w)", normalized_answer) is not None


def _resolved_required_mentions(
    resolved: dict[str, Any], diagnostics: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Resolve signed must-mention registrations to active unconditional obligations."""
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        return [], False
    snapshot, rule_set = publication.get("snapshot"), publication.get("rules")
    approvals = publication.get("approvals")
    if not isinstance(snapshot, dict) or not isinstance(rule_set, dict) or not isinstance(approvals, list):
        return [], False
    rules = rule_set.get("rules")
    bindings = rule_set.get("claim_bindings")
    coverage_reviews = rule_set.get("source_coverage_reviews", [])
    resolved_at = resolved.get("resolved_at")
    if (not isinstance(rules, list) or not isinstance(bindings, list) or not isinstance(coverage_reviews, list)
            or not isinstance(resolved_at, str) or len(resolved_at) < 10):
        return [], False
    signers = {item.get("reviewer_id") for item in approvals if isinstance(item, dict)}
    if len(signers) < 2 or any(not isinstance(item, str) for item in signers):
        return [], False
    rules_by_id = {rule.get("rule_id"): rule for rule in rules if isinstance(rule, dict)}
    bindings_by_id = {binding.get("binding_id"): binding for binding in bindings if isinstance(binding, dict)}
    reviews_by_clause = {
        item.get("clause_id"): item for item in coverage_reviews if isinstance(item, dict)
    }
    try:
        when = parse_as_of(rules, resolved_at[:10])
    except ValueError:
        return [], False

    definitions: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for record in diagnostics:
        binding_info = record.get("binding")
        binding_id = binding_info.get("binding_id") if isinstance(binding_info, dict) else None
        binding = bindings_by_id.get(binding_id)
        registry = binding.get("registry") if isinstance(binding, dict) else None
        claim = binding.get("claim") if isinstance(binding, dict) else None
        if not isinstance(registry, dict) or not isinstance(claim, dict):
            return [], False
        mentions = registry.get("must_mention", [])
        if not isinstance(mentions, list):
            return [], False
        registered_rule_ids = {mention.get("rule_id") for mention in mentions if isinstance(mention, dict)}
        scope = (claim.get("subject"), claim.get("action"), claim.get("object"))
        for rule in rules:
            if (not isinstance(rule, dict) or rule.get("kind") != "OBLIGATION"
                    or (rule.get("subject"), rule.get("action"), rule.get("object")) != scope):
                continue
            try:
                active = is_effective(rule, when)
                metadata = source_metadata(rule, snapshot, when)
            except (KeyError, TypeError, ValueError):
                return [], False
            if not active or (metadata is not None and metadata.get("status") == "OUTSIDE_EFFECTIVE_PERIOD"):
                continue
            if (rule.get("conditions") or rule.get("applies_to", {}) or rule.get("exceptions")
                    or rule.get("overridden_by") or not isinstance(rule.get("source"), list)
                    or len(rule["source"]) != 1 or rule.get("rule_id") not in registered_rule_ids
                    or (metadata is not None and metadata.get("status") != "ACTIVE")):
                return [], False
        for mention in mentions:
            if not isinstance(mention, dict):
                return [], False
            rule = rules_by_id.get(mention.get("rule_id"))
            if (not isinstance(rule, dict) or rule.get("kind") != "OBLIGATION" or rule.get("conditions")
                    or rule.get("applies_to", {}) or rule.get("exceptions") or rule.get("overridden_by")
                    or not isinstance(rule.get("source"), list) or len(rule["source"]) != 1):
                return [], False
            rule_review = rule.get("review")
            if (not isinstance(rule_review, dict) or rule_review.get("status") != "approved"
                    or not signers.issubset(set(rule_review.get("by", [])))):
                return [], False
            source = rule["source"][0]
            clause_id = source.get("clause") if isinstance(source, dict) else None
            source_review = reviews_by_clause.get(clause_id)
            if (not isinstance(source_review, dict) or source_review.get("disposition") != "GOVERNING"
                    or rule["rule_id"] not in source_review.get("rule_ids", [])):
                return [], False
            review_signers = set(source_review.get("review", {}).get("by", []))
            if not signers.issubset(review_signers):
                return [], False
            try:
                active = is_effective(rule, when)
                metadata = source_metadata(rule, snapshot, when)
            except (KeyError, TypeError, ValueError):
                return [], False
            if not active or (metadata is not None and metadata.get("status") == "OUTSIDE_EFFECTIVE_PERIOD"):
                continue
            if metadata is not None and metadata.get("status") != "ACTIVE":
                return [], False
            mention_id = mention.get("id")
            if not isinstance(mention_id, str):
                return [], False
            value = (mention, rule)
            previous = definitions.get(mention_id)
            if previous is not None and previous[0] != mention:
                return [], False
            definitions[mention_id] = value
    return [definitions[key][0] | {"_rule": definitions[key][1]} for key in sorted(definitions)], True


def _apply_signed_policy_diagnostics(
    resolved: dict[str, Any], report: dict[str, Any], diagnostics: list[dict[str, Any]], coverage: dict[str, Any],
) -> dict[str, Any]:
    """Apply deterministic claim results only after signed completeness and evidence gates pass."""
    if not coverage["policy_coverage_verified"]:
        return report
    required_mentions, mentions_verified = _resolved_required_mentions(resolved, diagnostics)
    if not mentions_verified:
        return report
    by_claim = {item["claim_id"]: item for item in diagnostics}
    publication = resolved["publication"]
    rule_set = publication["rules"]
    rules = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    decision_claims: list[dict[str, Any]] = []
    for claim in report["claims"]:
        diagnostic_record = by_claim[claim["claim_id"]]
        diagnostic = diagnostic_record["claim_diagnostic"]
        claim["verdict"] = diagnostic["diagnostic_verdict"]
        claim["decided_by"] = "signed_policy_claim_binding_v1"
        claim.pop("confidence", None)
        claim["evidence"] = _diagnostic_evidence(diagnostic)
        claim.pop("no_evidence_reason", None)
        analyses = _diagnostic_analyses(diagnostic)
        rule_ids = sorted({rule_id for analysis in analyses
                           for rule_id in analysis.get("governing_rules", [])
                           if isinstance(rule_id, str)})
        trace: dict[str, Any] = {
            "method": "signed_policy_claim_binding_v1",
            "binding_id": diagnostic_record["binding"]["binding_id"],
            "rules": rule_ids,
            "policy_coverage_verified": True,
        }
        for analysis in reversed(analyses):
            counterexample = analysis.get("denied_example")
            if isinstance(counterexample, dict) and isinstance(counterexample.get("facts"), dict):
                trace["counterexample"] = counterexample
                break
        claim["rule_trace"] = trace
        materialities = {rules[rule_id]["materiality"] for rule_id in rule_ids if rule_id in rules}
        claim["materiality"] = next(iter(materialities)) if len(materialities) == 1 else None
        decision_claims.append({"verdict": claim["verdict"], "materiality": claim["materiality"]})
        diagnostic_record["diagnostic_status"] = "VERIFIED_SIGNED_EXACT_PHRASE_POLICY"
        diagnostic_record["policy_coverage_verified"] = True
        diagnostic["coverage_verified"] = True
        diagnostic["registry_review_verified"] = True
    report["missing_required_facts"] = [
        {
            "fact": mention["fact"],
            "clause": mention["_rule"]["source"][0]["clause"],
            "materiality": mention["_rule"]["materiality"],
        }
        for mention in required_mentions
        if not any(_contains_required_phrase(report["answer"], phrase) for phrase in mention["phrases"])
    ]
    report["answer_verdict"] = aggregate_answer(decision_claims, report["missing_required_facts"])
    for item in diagnostics:
        item["answer_verdict"] = report["answer_verdict"]
    report["risk_score"] = None
    return report


def summarize_signed_source_coverage(resolved: dict[str, Any]) -> dict[str, Any]:
    """Summarize signed clause review completeness without asserting policy semantics."""
    publication = resolved.get("publication")
    if not isinstance(publication, dict):
        raise ValueError("The active policy store returned an invalid publication.")
    snapshot, rule_set = publication.get("snapshot"), publication.get("rules")
    approvals = publication.get("approvals")
    if not isinstance(snapshot, dict) or not isinstance(rule_set, dict) or not isinstance(approvals, list):
        raise ValueError("The active signed publication has an invalid coverage review structure.")
    clauses = snapshot.get("clauses")
    reviews = rule_set.get("source_coverage_reviews", [])
    rules = rule_set.get("rules")
    if not isinstance(clauses, list) or not isinstance(reviews, list) or not isinstance(rules, list):
        raise ValueError("The active signed publication has an invalid source coverage review.")
    signers = {
        item["reviewer_id"] for item in approvals
        if isinstance(item, dict) and isinstance(item.get("reviewer_id"), str)
    }
    if len(signers) != len(approvals) or len(signers) < 2:
        raise ValueError("The active signed publication has an invalid signer set.")
    coverage = summarize_source_coverage_reviews(snapshot, rule_set, required_reviewer_ids=signers)
    unresolved_count = int(coverage["missing_count"]) + int(coverage["unresolved_count"])
    unresolved_ids = sorted([*coverage["missing_clause_ids"], *coverage["unresolved_clause_ids"]])
    return {
        "schema_version": "0.1",
        "complete": coverage["complete"],
        "source_clause_count": coverage["source_clause_count"],
        "reviewed_clause_count": coverage["review_count"],
        "approved_clause_count": coverage["approved_count"],
        "governing_clause_count": coverage["governing_count"],
        "non_governing_clause_count": coverage["non_governing_count"],
        "unresolved_clause_count": unresolved_count,
        "unresolved_clause_ids": unresolved_ids[:100],
        "unresolved_clause_ids_truncated": unresolved_count > 100,
        "semantic_policy_coverage_verified": False,
    }


def diagnose_signed_bound_claims(
    resolved: dict[str, Any],
    report: dict[str, Any],
    customer_context: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Diagnose unique approved bindings before the whole-answer coverage gate."""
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
            "dependencies": _diagnostic_dependencies(
                binding["binding_id"], binding["phrase"], structured,
                [item["id"] for item in binding.get("registry", {}).get("must_mention", [])],
            ),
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
        )).model_dump(mode="json", exclude_unset=True)
        if span is not None:
            span.set_attribute("grounded.verifier.claim_count", len(report["claims"]))
            span.set_attribute("grounded.verifier.answer_verdict", report["answer_verdict"])
    with pipeline_stage("grounded.policy.signed_diagnostics") as span:
        diagnostics, diagnostics_truncated = diagnose_signed_bound_claims(
            resolved, report, customer_context,
        )
        coverage = summarize_signed_binding_coverage(resolved, report, diagnostics)
        report = _apply_signed_policy_diagnostics(resolved, report, diagnostics, coverage)
        if coverage["policy_coverage_verified"]:
            report = validate_report(report).model_dump(mode="json", exclude_unset=True)
            report["provenance"]["report_hash"] = report_hash(report)
        if span is not None:
            span.set_attribute("grounded.policy.diagnostic_count", len(diagnostics))
            span.set_attribute("grounded.policy.diagnostics_truncated", diagnostics_truncated)
            span.set_attribute("grounded.policy.coverage_verified", coverage["policy_coverage_verified"])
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
        "policy_diagnostics": diagnostics,
        "policy_diagnostics_truncated": diagnostics_truncated,
        "policy_coverage": coverage,
        "impact_review": {
            "snapshot_id": snapshot_id,
            "diagnostics_truncated": diagnostics_truncated,
            "dependencies": {
                "method": "signed_phrase_diagnostic_dependencies",
                "coverage_verified": False,
                "claims": [
                    {
                        "claim_id": item["claim_id"],
                        "action": item["claim_diagnostic"].get("claim", {}).get("action"),
                        "clauses": item["dependencies"]["clauses"],
                        "rules": item["dependencies"]["rules"],
                        "binding_ids": item["dependencies"]["binding_ids"],
                        "binding_phrases": item["dependencies"]["binding_phrases"],
                        "required_fact_ids": item["dependencies"].get("required_fact_ids", []),
                    }
                    for item in diagnostics
                ],
            },
        },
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
    report = validate_report(report).model_dump(mode="json", exclude_unset=True)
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
