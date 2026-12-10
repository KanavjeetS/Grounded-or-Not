"""Run a structured claim diagnostic against the signed policy active at a time."""

from pathlib import Path
from typing import Any

from grounded.claim_reasoning import diagnose_claim
from grounded.policy_store import resolve_publication_at


def diagnose_published_claim_at(
    store: Path,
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
