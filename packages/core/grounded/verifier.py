"""The first deterministic verification pipeline.

Only an exact policy echo or a narrowly contained duration subset can currently
receive factual support; all other provisional sentence candidates are routed
to review.
"""

from hashlib import sha256
import json
import re
import unicodedata
from typing import Any

from grounded.checkworthiness import is_standalone_nonclaim_phrase
from grounded.claim_classification import classify_sentence
from grounded.normalization import extract_durations
from grounded.money import extract_money
from grounded.dates import extract_dates
from grounded.conditions import extract_condition_spans
from grounded.quantities import extract_quantities
from grounded.policy import text_paragraphs
from grounded.replay import report_hash
from grounded.aggregation import aggregate_answer
from grounded.segmentation import segment_answer
from grounded.contracts import validate_report, validate_request
from grounded.surface_markers import extract_surface_markers
from grounded.decomposition_guards import extract_context_references, guard_segmentation
from grounded.slot_validation import compare_durations

PIPELINE_VERSION = "0.34.0-conditional-duration-guard"
EXHAUSTIVE_CLAUSE_LIMIT = 200
_CONDITIONAL_CUE = re.compile(
    r"\b(?:if|unless|when|whenever|provided\s+that|only\s+if|as\s+long\s+as|"
    r"except(?:\s+(?:when|if))?|subject\s+to)\b",
    re.IGNORECASE,
)


def _exact_policy_echo(claim: str, paragraphs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the sole policy paragraph that matches a claim except whitespace.

    This narrow identity check is not semantic verification. It is safe only for
    an unqualified, context-free claim whose complete text is copied from one
    unique policy paragraph.
    """
    def key(value: str) -> str:
        return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()

    normalized = key(claim)
    if not normalized:
        return None
    matches = [item for item in paragraphs if key(item["text"]) == normalized]
    return matches[0] if len(matches) == 1 else None


def _duration_subset_policy_match(
    claim: str, paragraphs: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Compare duration claims against a sole paragraph with an exact text remainder."""
    if len(paragraphs) != 1:
        return None
    paragraph = paragraphs[0]["text"]
    if (extract_condition_spans(claim) or extract_context_references(claim)
            or extract_condition_spans(paragraph) or extract_context_references(paragraph)):
        return None
    # The condition span extractor deliberately leaves undelimited clauses unresolved.
    # Such clauses still block automatic duration conclusions even without an exact span.
    if _CONDITIONAL_CUE.search(claim) or _CONDITIONAL_CUE.search(paragraph):
        return None
    claim_durations = extract_durations(claim)
    policy_durations = extract_durations(paragraph)
    if len(claim_durations) != 1 or len(policy_durations) != 1:
        return None
    claim_slot, policy_slot = claim_durations[0], policy_durations[0]
    if claim_slot["anchor"] is None or policy_slot["anchor"] is None:
        return None

    def only_duration_quantities(text: str, slot: dict[str, Any]) -> bool:
        start, end = slot["span"]
        return all(marker["kind"] == "quantity"
                   and start <= marker["span"][0] < marker["span"][1] <= end
                   for marker in extract_surface_markers(text))

    if not only_duration_quantities(claim, claim_slot) or not only_duration_quantities(paragraph, policy_slot):
        return None

    def without_duration(text: str, slot: dict[str, Any]) -> str:
        start, end = slot["span"]
        remainder = text[:start] + text[end:]
        return re.sub(r"\s+", " ", unicodedata.normalize("NFC", remainder)).strip()

    if without_duration(claim, claim_slot) != without_duration(paragraph, policy_slot):
        return None

    def predicate(slot: dict[str, Any]) -> dict[str, Any]:
        value = {"variable": "duration", "unit": slot["unit"],
                 "comparator": slot["comparator"], "anchor": slot["anchor"]}
        if "range" in slot:
            value["range"] = slot["range"]
        else:
            value["value"] = slot["value"]
        return value

    comparison = compare_durations(predicate(claim_slot), predicate(policy_slot))
    if comparison["status"] not in {"CONTAINED", "COUNTEREXAMPLE"}:
        return None
    return paragraphs[0], comparison


def verify(answer: str, policy: str, question: str = "", *,
           customer_context: dict[str, Any] | None = None,
           conversation: list[dict[str, Any]] | None = None,
           use_tier_a: bool = False, entailment_screen: bool = False, entailment_model_screen: bool = False,
           policy_clause_ids: list[str] | None = None) -> dict[str, Any]:
    """Create a review report for an answer against the supplied policy text."""
    if not answer.strip():
        raise ValueError("The answer must not be empty.")
    if not policy.strip():
        raise ValueError("The policy must not be empty.")
    if customer_context is not None and not isinstance(customer_context, dict):
        raise ValueError("Customer context must be an object.")
    if conversation is not None and not isinstance(conversation, list):
        raise ValueError("Conversation must be an array.")

    request: dict[str, object] = {"answer": answer, "policy_set": policy, "question": question}
    if customer_context is not None:
        request["customer_context"] = customer_context
    if conversation is not None:
        request["conversation"] = conversation
    validate_request(request)

    # Include all inputs in the report identity, including the question even though
    # the initial verifier cannot yet use it to determine intent.
    parser_identity = None
    parser = None
    if use_tier_a:
        from grounded.tier_a_decomposer import load_tier_a_parser

        parser, parser_identity = load_tier_a_parser()
    input_bytes = json.dumps(
        {"pipeline": PIPELINE_VERSION, "answer": answer, "policy": policy, "question": question,
         "customer_context": customer_context, "conversation": conversation,
         "tier_a_parser": parser_identity, "policy_clause_ids": policy_clause_ids},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    policy_hash = sha256(policy.encode("utf-8")).hexdigest()
    paragraphs = text_paragraphs(policy)
    if policy_clause_ids is not None and (
        len(policy_clause_ids) != len(paragraphs)
        or any(not isinstance(clause_id, str) or not clause_id.strip() for clause_id in policy_clause_ids)
        or len(policy_clause_ids) != len(set(policy_clause_ids))
    ):
        raise ValueError("Policy clause IDs must provide one unique nonempty citation for each policy paragraph.")

    def policy_reference(index: int, paragraph: dict[str, Any]) -> str:
        clause_id = policy_clause_ids[index - 1] if policy_clause_ids is not None else f"inline-policy/{index}"
        return f"{clause_id}#{sha256(paragraph['text'].encode('utf-8')).hexdigest()}"

    exhaustive = len(paragraphs) <= EXHAUSTIVE_CLAUSE_LIMIT
    candidates: list[dict[str, Any]] = [
        {"clause": policy_reference(index, item),
         "text": item["text"], "chars": item["chars"]}
        for index, item in enumerate(paragraphs, start=1)
    ] if exhaustive else []
    candidate_segmentation = segment_answer(answer)
    if parser is not None:
        from grounded.tier_a_decomposer import decompose_clear_coordination

        parsed_segmentation = decompose_clear_coordination(answer, parser)
        if parsed_segmentation is not None:
            candidate_segmentation = parsed_segmentation
    segmentation = guard_segmentation(answer, candidate_segmentation)
    claims: list[dict[str, Any]] = []
    retrieval_attached = False
    # Literal source identity and an anchored duration-only comparison do not
    # depend on intent or customer context. Claim-level guards below still
    # prevent qualified or unresolved contextual claims from being auto-supported.
    exact_echo_enabled = exhaustive
    for index, (start, end) in enumerate(segmentation["spans"], start=1):
        source_text = answer[start:end]
        text = source_text
        if segmentation["method"] == "dependency_parser_candidates" and index == 2:
            text = re.sub(r"^\s*(?:and|but)\b\s*", "", source_text, count=1, flags=re.IGNORECASE)
            if not text.strip():
                text = source_text
            shared_subject = segmentation.get("shared_subject_text")
            if isinstance(shared_subject, str):
                text = f"{shared_subject} {text.lstrip()}"
        checkworthy = not is_standalone_nonclaim_phrase(text)
        claim_kind, classification_method = classify_sentence(text)
        durations = extract_durations(source_text)
        markers = extract_surface_markers(source_text)
        amounts = extract_money(source_text)
        dates = extract_dates(source_text)
        condition_spans = [
            [offset + start, end + start] for offset, end in extract_condition_spans(source_text)
        ]
        quantities = extract_quantities(source_text)
        context_references = extract_context_references(source_text)
        for duration in durations:
            duration["span"] = [offset + start for offset in duration["span"]]
            if duration["anchor_span"] is not None:
                duration["anchor_span"] = [offset + start for offset in duration["anchor_span"]]
        for marker in markers:
            marker["span"] = [offset + start for offset in marker["span"]]
        for amount in amounts:
            amount["span"] = [offset + start for offset in amount["span"]]
        for calendar_date in dates:
            calendar_date["span"] = [offset + start for offset in calendar_date["span"]]
        for quantity in quantities:
            quantity["span"] = [offset + start for offset in quantity["span"]]
        for reference in context_references:
            reference["span"] = [offset + start for offset in reference["span"]]
        claim: dict[str, Any] = {
            "claim_id": f"c{index}", "text": text, "claim_kind": claim_kind,
            "classification_method": classification_method, "answer_span": [start, end],
            "condition_spans": condition_spans, "context_references": context_references,
            "verdict": "ABSTAIN" if checkworthy else "NOT_CHECKWORTHY",
            "materiality": None, "slots": {"durations": durations, "markers": markers, "amounts": amounts, "dates": dates, "quantities": quantities}, "evidence": [],
        }
        echo = _exact_policy_echo(text, paragraphs) if exact_echo_enabled and checkworthy else None
        if (echo is not None and claim_kind == "factual_candidate"
                and not condition_spans and not context_references):
            claim["verdict"] = "SUPPORTED"
            claim["decided_by"] = "exact_policy_echo_v1"
            claim["evidence"] = [{
                "clause": policy_reference(paragraphs.index(echo) + 1, echo),
                "role": "primary", "text": echo["text"], "chars": echo["chars"],
            }]
        if (claim["verdict"] == "ABSTAIN" and exact_echo_enabled and checkworthy
                and claim_kind == "factual_candidate"):
            duration_match = _duration_subset_policy_match(text, paragraphs)
            if duration_match is not None:
                duration_policy, comparison = duration_match
                if comparison["status"] == "CONTAINED":
                    claim["verdict"] = "SUPPORTED"
                    claim["decided_by"] = "exact_duration_subset_v1"
                    duration_rule = "duration_predicate_containment"
                else:
                    claim["verdict"] = "CONTRADICTED"
                    claim["decided_by"] = "exact_duration_conflict_v1"
                    duration_rule = "duration_predicate_counterexample"
                claim["rule_trace"] = {
                    "rules": ["exact_remainder_match", duration_rule],
                    "duration_comparison": comparison,
                }
                claim["evidence"] = [{
                    "clause": policy_reference(paragraphs.index(duration_policy) + 1, duration_policy),
                    "role": "primary", "text": duration_policy["text"], "chars": duration_policy["chars"],
                }]
        if text != source_text:
            claim["source_text"] = source_text
        syntax_by_claim = segmentation.get("syntactic_slots")
        if (isinstance(syntax_by_claim, list) and index <= len(syntax_by_claim)
                and isinstance(syntax_by_claim[index - 1], list)):
            claim["syntactic_slots"] = syntax_by_claim[index - 1]
        if checkworthy and claim["verdict"] == "ABSTAIN":
            claim["no_evidence_reason"] = "Semantic policy binding and evidence verification are not available for this claim."
        if checkworthy and not retrieval_attached:
            claim["candidate_retrieval"] = {"method": "exhaustive_paragraphs", "status": "complete" if exhaustive else "limit_exceeded",
                                            "total_clauses": len(paragraphs), "candidates": candidates}
            retrieval_attached = True
        claims.append(claim)
    report: dict[str, Any] = {
        "schema_version": "2.0",
        "report_id": f"r_{sha256(input_bytes).hexdigest()}",
        "answer": answer,
        "answer_verdict": "NEEDS_REVIEW",
        "risk_score": None,
        "claims": claims,
        "segmentation": {"method": segmentation["method"], "reason": segmentation["reason"]},
        "missing_required_facts": [],
        "provenance": {
            "snapshot": f"sha256:{policy_hash}",
            "pipeline": PIPELINE_VERSION,
            "degraded": True,
        },
    }
    if parser_identity is not None:
        report["provenance"]["models"] = {"tier_a_decomposer": parser_identity}
    report["answer_verdict"] = aggregate_answer(report["claims"], report["missing_required_facts"])
    report["provenance"]["report_hash"] = report_hash(report)
    validate_report(report)
    if entailment_screen and entailment_model_screen:
        raise ValueError("Choose only one entailment screen.")
    if entailment_model_screen:
        from grounded.runtime_nli import runtime_model_screen

        return runtime_model_screen(report)
    if entailment_screen:
        from grounded.entailment import screen_verified_report

        return screen_verified_report(report)
    return report
