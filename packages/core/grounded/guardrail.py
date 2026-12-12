"""Conservative delivery decisions for complete verification reports."""

from typing import Any, Literal


GuardrailAction = Literal["allow", "block", "handoff"]


def decide_delivery(report: dict[str, Any]) -> dict[str, Any]:
    """Map a completed report to a fail-closed, provisional delivery action.

    This adapter intentionally does not infer intent, regenerate answers, or
    treat degraded verification as a pass. It is a decision boundary for
    integrations; it is not a production gateway policy engine.
    """
    verdict = report.get("answer_verdict")
    provenance = report.get("provenance")
    # Missing or malformed degradation metadata cannot authorize delivery.
    degraded = not isinstance(provenance, dict) or provenance.get("degraded") is not False
    if degraded:
        action: GuardrailAction = "handoff"
        reason = "verification_degraded"
    elif verdict == "GROUNDED":
        action = "allow"
        reason = "grounded"
    elif verdict == "POLICY_VIOLATION":
        action = "block"
        reason = "policy_violation"
    elif verdict in {"PARTIALLY_GROUNDED", "NEEDS_REVIEW"}:
        action = "handoff"
        reason = "verification_incomplete"
    else:
        action = "handoff"
        reason = "unknown_verdict"
    return {
        "schema_version": "0.1",
        "action": action,
        "reason": reason,
        "provisional": True,
        "answer_verdict": verdict if isinstance(verdict, str) else None,
        "report_id": report.get("report_id") if isinstance(report.get("report_id"), str) else None,
    }
