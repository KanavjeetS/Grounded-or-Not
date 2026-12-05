"""The first deterministic verification pipeline.

Until policy compilation and evidence checks are available, the pipeline retains the
complete answer as a single claim and routes it to review. This avoids losing a
condition during decomposition or asserting an unsupported decision.
"""

from hashlib import sha256
import json


def verify(answer: str, policy: str, question: str = "") -> dict:
    """Create a review report for an answer against the supplied policy text."""
    if not answer.strip():
        raise ValueError("The answer must not be empty.")
    if not policy.strip():
        raise ValueError("The policy must not be empty.")

    # Include all inputs in the report identity, including the question even though
    # the initial verifier cannot yet use it to determine intent.
    input_bytes = json.dumps(
        {"answer": answer, "policy": policy, "question": question},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    policy_hash = sha256(policy.encode("utf-8")).hexdigest()
    return {
        "schema_version": "2.0",
        "report_id": f"r_{sha256(input_bytes).hexdigest()}",
        "answer": answer,
        "answer_verdict": "NEEDS_REVIEW",
        "risk_score": None,
        "claims": [{
            "claim_id": "c1",
            "text": answer,
            "answer_span": [0, len(answer)],
            "verdict": "ABSTAIN",
            "materiality": "informational",
            "evidence": [],
            "no_evidence_reason": "Policy compilation and evidence verification are not available yet.",
        }],
        "missing_required_facts": [],
        "provenance": {
            "snapshot": f"sha256:{policy_hash}",
            "pipeline": "0.1.0-review-only",
            "degraded": True,
        },
    }
