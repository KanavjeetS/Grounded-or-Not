"""Attach experimental model observations to a review-only answer report."""

from typing import Any

from grounded.ensemble_diagnostic import diagnose_ensemble
from grounded.grounding_diagnostic import ModelUnavailable
from grounded.verifier import verify


MAX_MODEL_CLAIMS = 8


def review_with_models(
    answer: str, policy: str, question: str, grounding_service: Any, nli_service: Any, *,
    customer_context: dict[str, Any] | None = None,
    conversation: list[dict[str, Any]] | None = None,
    use_tier_a_decomposer: bool = False,
) -> dict[str, Any]:
    """Score provisional claims against supplied policy; never alter the report verdict."""
    report = verify(answer, policy, question, customer_context=customer_context, conversation=conversation,
                    use_tier_a=use_tier_a_decomposer)
    observations: list[dict[str, Any]] = []
    stopped = False
    for index, claim in enumerate(report["claims"]):
        if index >= MAX_MODEL_CLAIMS:
            observations.append({"claim_id": claim["claim_id"], "status": "skipped", "reason": "Model claim limit reached."})
            continue
        if stopped:
            observations.append({"claim_id": claim["claim_id"], "status": "skipped", "reason": "A model was unavailable earlier in this request."})
            continue
        try:
            signals = diagnose_ensemble(grounding_service, nli_service, policy, claim["text"], chunked=True)
            observations.append({"claim_id": claim["claim_id"], "status": "scored", "signals": signals})
        except ModelUnavailable as error:
            observations.append({"claim_id": claim["claim_id"], "status": "unavailable", "reason": str(error)})
            stopped = True
        except ValueError:
            observations.append({"claim_id": claim["claim_id"], "status": "unavailable",
                                 "reason": "The selected evidence or claim could not be processed within model limits."})
        except RuntimeError:
            observations.append({"claim_id": claim["claim_id"], "status": "unavailable", "reason": "Local model inference failed."})
            stopped = True
    return {"schema_version": "0.1", "report": report,
            "model_analysis": {"scope": "full_supplied_policy_and_provisional_claims", "calibrated": False,
                               "status": "complete" if all(item["status"] == "scored" for item in observations) else "partial",
                               "observations": observations}}
