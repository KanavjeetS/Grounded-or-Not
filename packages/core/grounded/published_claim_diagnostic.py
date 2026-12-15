"""Run a structured claim diagnostic against the signed policy active at a time."""

from pathlib import Path
from typing import Any

from grounded.claim_reasoning import diagnose_claim
from grounded.claim_binding import normalize_bound_phrase
from grounded.segmentation import segment_answer
from grounded.decomposition_guards import guard_segmentation
from grounded.policy_store import PostgresPolicyStoreRoot, resolve_publication_at


def diagnose_published_claim_at(
    store: Path | PostgresPolicyStoreRoot,
    timestamp: str,
    keyring: dict[str, Any],
    claim: dict[str, Any],
    registry: dict[str, Any],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve and authenticate the active publication before diagnosing a supplied claim.

    The diagnostic remains a candidate because the structured claim mapping and
    caller-supplied required-facts registry are not independently verified here.
    """
    resolved = resolve_publication_at(store, timestamp, keyring)
    publication = resolved["publication"]
    resolved_as_of = resolved["resolved_at"][:10]
    result = diagnose_claim(publication["snapshot"], publication["rules"], claim,
                            registry, context, resolved_as_of)
    return {
        "schema_version": "0.1",
        "diagnostic_status": "UNVERIFIED_STRUCTURED_CLAIM_CANDIDATE",
        "policy_resolution": {
            "resolved_at": resolved["resolved_at"],
            "activation_event": resolved["activation_event"],
            "publication_hash": publication["publication_hash"],
            "bundle_hash": publication["bundle_hash"],
            "snapshot_id": publication["snapshot"]["snapshot_id"],
            "policy_as_of": resolved_as_of,
            "signature_verification": "verified_against_caller_supplied_keyring",
        },
        "claim_diagnostic": result,
        "natural_language_mapping_verified": False,
        "registry_review_verified": False,
        "policy_coverage_verified": False,
    }


def diagnose_published_phrase_at(
    store: Path | PostgresPolicyStoreRoot,
    timestamp: str,
    keyring: dict[str, Any],
    answer: str,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve one whole-answer exact phrase from the signed active publication.

    The result remains a candidate until governing-rule coverage and verdict
    aggregation are independently verified.
    """
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 100_000:
        raise ValueError("Answer must be nonempty and at most 100000 characters.")
    segmentation = guard_segmentation(answer, segment_answer(answer))
    if len(segmentation["spans"]) != 1:
        return {
            "schema_version": "0.1", "diagnostic_status": "UNBOUND_EXACT_PHRASE",
            "answer_verdict": "NEEDS_REVIEW", "segmentation": segmentation,
            "natural_language_mapping_verified": False, "registry_review_verified": False,
            "policy_coverage_verified": False,
            "reason": "Exact phrase diagnostics require one complete claim; multi-claim answers remain under review.",
        }
    start, end = segmentation["spans"][0]
    phrase = answer[start:end]
    if len(phrase) > 2_000:
        return {
            "schema_version": "0.1", "diagnostic_status": "UNBOUND_EXACT_PHRASE",
            "answer_verdict": "NEEDS_REVIEW", "segmentation": segmentation,
            "natural_language_mapping_verified": False, "registry_review_verified": False,
            "policy_coverage_verified": False,
            "reason": "The complete claim exceeds the 2000-character phrase-binding limit.",
        }
    resolved = resolve_publication_at(store, timestamp, keyring)
    publication = resolved["publication"]
    bindings = publication["rules"].get("claim_bindings", [])
    normalized = normalize_bound_phrase(phrase)
    matches = [binding for binding in bindings if normalize_bound_phrase(binding["phrase"]) == normalized]
    if len(matches) != 1:
        return {
            "schema_version": "0.1",
            "diagnostic_status": "UNBOUND_EXACT_PHRASE",
            "answer_verdict": "NEEDS_REVIEW",
            "answer": answer,
            "segmentation": segmentation,
            "policy_resolution": {
                "resolved_at": resolved["resolved_at"],
                "activation_event": resolved["activation_event"],
                "publication_hash": publication["publication_hash"],
                "bundle_hash": publication["bundle_hash"],
                "snapshot_id": publication["snapshot"]["snapshot_id"],
                "policy_as_of": resolved["resolved_at"][:10],
                "signature_verification": "verified_against_caller_supplied_keyring",
            },
            "natural_language_mapping_verified": False,
            "registry_review_verified": False,
            "policy_coverage_verified": False,
            "reason": "No unique approved exact-phrase binding exists in the active publication.",
        }

    binding = matches[0]
    if binding["review"]["status"] != "approved":
        raise ValueError("The matching phrase binding is not approved in the active publication.")
    resolved_as_of = resolved["resolved_at"][:10]
    result = diagnose_claim(
        publication["snapshot"], publication["rules"], binding["claim"], binding["registry"], context, resolved_as_of,
    )
    return {
        "schema_version": "0.1",
        "diagnostic_status": "VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE",
        "answer_verdict": "NEEDS_REVIEW",
        "answer": answer,
        "segmentation": segmentation,
        "binding": {"binding_id": binding["binding_id"], "phrase": binding["phrase"],
                    "reviewers": binding["review"]["by"]},
        "policy_resolution": {
            "resolved_at": resolved["resolved_at"],
            "activation_event": resolved["activation_event"],
            "publication_hash": publication["publication_hash"],
            "bundle_hash": publication["bundle_hash"],
            "snapshot_id": publication["snapshot"]["snapshot_id"],
            "policy_as_of": resolved_as_of,
            "signature_verification": "verified_against_caller_supplied_keyring",
        },
        "claim_diagnostic": result,
        "natural_language_mapping_verified": True,
        "registry_review_verified": True,
        "policy_coverage_verified": False,
    }
