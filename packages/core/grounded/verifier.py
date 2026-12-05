"""The first deterministic verification pipeline.

Until policy compilation and evidence checks are available, the pipeline retains the
complete answer as a single claim and routes it to review. This avoids losing a
condition during decomposition or asserting an unsupported decision.
"""

from hashlib import sha256
import json

from grounded.normalization import extract_durations

PIPELINE_VERSION = "0.2.0-review-only"


def verify(answer: str, policy: str, question: str = "", *,
           customer_context: dict | None = None, conversation: list | None = None) -> dict:
    """Create a review report for an answer against the supplied policy text."""
    if not answer.strip():
        raise ValueError("The answer must not be empty.")
    if not policy.strip():
        raise ValueError("The policy must not be empty.")
    if customer_context is not None and not isinstance(customer_context, dict):
        raise ValueError("Customer context must be an object.")
    if conversation is not None and not isinstance(conversation, list):
        raise ValueError("Conversation must be an array.")

    # Include all inputs in the report identity, including the question even though
    # the initial verifier cannot yet use it to determine intent.
    input_bytes = json.dumps(
        {"pipeline": PIPELINE_VERSION, "answer": answer, "policy": policy, "question": question,
         "customer_context": customer_context, "conversation": conversation},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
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
            "materiality": None,
            "slots": {"durations": extract_durations(answer)},
            "evidence": [],
            "no_evidence_reason": "Policy compilation and evidence verification are not available yet.",
        }],
        "missing_required_facts": [],
        "provenance": {
            "snapshot": f"sha256:{policy_hash}",
            "pipeline": PIPELINE_VERSION,
            "degraded": True,
        },
    }
