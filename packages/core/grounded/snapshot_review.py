"""Prepare snapshot-bound, provisional evidence for answer review."""

from pathlib import Path
from typing import Any

from grounded.ensemble_diagnostic import diagnose_ensemble
from grounded.claim_reasoning import diagnose_claim
from grounded.evidence import close_evidence
from grounded.grounding_diagnostic import ModelUnavailable
from grounded.policy import validate_draft_snapshot, validate_rules
from grounded.retrieval import search_index
from grounded.segmentation import segment_answer
from grounded.decomposition_guards import guard_segmentation


EXHAUSTIVE_LIMIT = 200
CLAIM_LIMIT = 8


def review_snapshot(snapshot: dict[str, Any], rules: dict[str, Any], answer: str, *, action: str | None = None,
                    index_path: Path | None = None, include_models: bool = False,
                    embedding_model_dir: Path | None = None,
                    reranker_model_dir: Path | None = None,
                    grounding_service: Any = None, nli_service: Any = None,
                    bindings: list[dict[str, Any]] | None = None,
                    customer_context: dict[str, Any] | None = None, as_of: str | None = None) -> dict[str, Any]:
    """Retrieve proposed evidence and optionally score it without assigning verdicts."""
    validate_draft_snapshot(snapshot)
    errors = validate_rules(rules, snapshot)
    if errors:
        raise ValueError("Invalid rule set: " + " ".join(errors))
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 100_000:
        raise ValueError("Answer must be nonempty and at most 100000 characters.")
    if action is not None and (not isinstance(action, str) or not action.strip()):
        raise ValueError("Action must be a nonempty string when supplied.")
    if type(include_models) is not bool:
        raise ValueError("include_models must be a boolean.")
    if include_models and (grounding_service is None or nli_service is None):
        raise ValueError("Both model services are required when model analysis is requested.")
    if action and not any(rule["action"] == action for rule in rules["rules"]):
        raise ValueError(f"Unknown policy action: {action}")
    segmentation = guard_segmentation(answer, segment_answer(answer))
    if bindings is None:
        bindings = []
    if not isinstance(bindings, list) or len(bindings) > CLAIM_LIMIT:
        raise ValueError("Bindings must be an array of at most eight claim bindings.")
    spans: dict[str, str] = {
        f"c{index + 1}": answer[start:end]
        for index, (start, end) in enumerate(segmentation["spans"][:CLAIM_LIMIT])
    }
    analyses: dict[str, dict[str, Any]] = {}
    for binding in bindings:
        if (not isinstance(binding, dict) or set(binding) != {"claim_id", "text", "claim", "registry"} or
            not isinstance(binding["claim_id"], str) or binding["claim_id"] not in spans or
            binding["claim_id"] in analyses or not isinstance(binding["text"], str) or
            binding["text"] != spans[binding["claim_id"]]):
            raise ValueError("Each binding must uniquely identify a current provisional claim with exact matching text.")
        diagnostic = diagnose_claim(snapshot, rules, binding["claim"], binding["registry"], customer_context, as_of)
        bound_action = diagnostic["claim"]["action"]
        if action and action != bound_action:
            raise ValueError("The caller-selected action conflicts with a structured claim binding.")
        analyses[binding["claim_id"]] = {"claim_binding_verified": False, "diagnostic": diagnostic}
    clauses: list[dict[str, Any]] = snapshot["clauses"]
    exhaustive = len(clauses) <= EXHAUSTIVE_LIMIT
    claims: list[dict[str, Any]] = []
    models_unavailable = False
    for index, (start, end) in enumerate(segmentation["spans"]):
        claim: dict[str, Any] = {"claim_id": f"c{index + 1}", "text": answer[start:end], "answer_span": [start, end],
                                 "verdict": "ABSTAIN", "evidence": []}
        structured = analyses.get(claim["claim_id"])
        if structured:
            claim["structured_analysis"] = structured
        claim_action: str | None = structured["diagnostic"]["claim"]["action"] if structured else action
        if index >= CLAIM_LIMIT:
            claim.update({"retrieval_status": "skipped", "reason": "Claim review limit reached."})
            claims.append(claim)
            continue
        if exhaustive:
            closure = close_evidence(snapshot, rules, [clause["clause_id"] for clause in clauses], claim_action)
            retrieval = {"method": "exhaustive", "candidate_count": len(clauses), "candidate_truncated": False}
        elif index_path is None:
            claim.update({"retrieval_status": "requires_index", "reason": "A local snapshot index is required above 200 clauses."})
            claims.append(claim)
            continue
        else:
            found = search_index(snapshot, index_path, claim["text"], limit=50, rule_set=rules, action=claim_action,
                                 embedding_model_dir=embedding_model_dir,
                                 reranker_model_dir=reranker_model_dir)
            closure = found["closure"]
            retrieval = {"method": found["retrieval"], "candidate_count": found["match_count"],
                         "candidate_truncated": found["candidate_truncated"]}
            if "retrieval_provenance" in found:
                retrieval["provenance"] = found["retrieval_provenance"]
        claim.update({"retrieval_status": "complete", "retrieval": retrieval,
                      "closure_truncated": closure["truncated"], "reference_analysis": closure["reference_analysis"],
                      "evidence": closure["evidence"]})
        if include_models:
            if models_unavailable:
                claim["model_analysis"] = {"status": "skipped", "reason": "A model was unavailable earlier in this request."}
            elif not closure["evidence"]:
                claim["model_analysis"] = {"status": "skipped", "reason": "No candidate evidence was found."}
            elif retrieval["candidate_truncated"] or closure["truncated"]:
                claim["model_analysis"] = {"status": "skipped", "reason": "Candidate retrieval or rule closure was truncated."}
            elif closure["reference_analysis"]["issues"]:
                claim["model_analysis"] = {"status": "skipped", "reason": "Explicit policy references are missing or ambiguous."}
            else:
                context_parts: list[str] = []
                context_map: list[dict[str, Any]] = []
                offset = 0
                for item in closure["evidence"]:
                    if context_parts:
                        offset += 2
                    context_parts.append(item["text"])
                    context_map.append({"clause": item["clause"], "context_chars": [offset, offset + len(item["text"])],
                                        "document": item["document"], "document_chars": item["chars"]})
                    if "page" in item:
                        context_map[-1]["page"] = item["page"]
                    if "source_path" in item:
                        context_map[-1]["source_path"] = item["source_path"]
                    if "source_regions" in item:
                        context_map[-1]["source_regions"] = item["source_regions"]
                    offset += len(item["text"])
                try:
                    signals = diagnose_ensemble(grounding_service, nli_service, "\n\n".join(context_parts), claim["text"], chunked=True)
                    claim["model_analysis"] = {"status": "scored", "context_map": context_map, "signals": signals}
                except ModelUnavailable as error:
                    claim["model_analysis"] = {"status": "unavailable", "reason": str(error)}
                    models_unavailable = True
                except ValueError:
                    claim["model_analysis"] = {"status": "unavailable", "reason": "Evidence or claim exceeds model limits."}
                except RuntimeError:
                    claim["model_analysis"] = {"status": "unavailable", "reason": "Local model inference failed."}
                    models_unavailable = True
        claims.append(claim)
    dependency_records: list[dict[str, Any]] = []
    for claim in claims:
        evidence = claim.get("evidence", [])
        retrieval = claim.get("retrieval", {})
        structured = analyses.get(claim["claim_id"])
        claim_action = structured["diagnostic"]["claim"]["action"] if structured else action
        dependency_records.append({
            "claim_id": claim["claim_id"],
            "action": claim_action,
            "clauses": sorted({item["clause"] for item in evidence}),
            "rules": sorted({rule_id for item in evidence for rule_id in item.get("rules", [])}),
            "retrieval_status": claim["retrieval_status"],
            "retrieval_complete": retrieval.get("candidate_truncated") is False,
            "closure_complete": claim.get("closure_truncated") is False,
            "reference_links_verified": claim.get("reference_analysis", {}).get("verified", False),
            "coverage_verified": False,
        })
    return {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"], "snapshot_status": snapshot["status"],
            "analysis_scope": "supplied_draft_snapshot_and_rules", "coverage_verified": False,
            "action_binding_verified": False, "segmentation": {"method": segmentation["method"], "reason": segmentation["reason"]},
            "answer": answer, "answer_verdict": "NEEDS_REVIEW", "claims": claims,
            "dependencies": {"schema_version": "0.1", "method": "candidate_evidence_closure",
                             "coverage_verified": False, "claims": dependency_records}}
