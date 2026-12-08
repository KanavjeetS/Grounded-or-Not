"""Deterministic answer verdicts from already-decided claims and findings."""

from typing import Any

CLAIM_VERDICTS = frozenset({"SUPPORTED", "CONDITION_OMITTED", "CONTRADICTED", "UNSUPPORTED",
                            "OFF_TOPIC", "NOT_CHECKWORTHY", "ABSTAIN"})
MATERIALITIES = frozenset({"money", "time_limit", "eligibility", "legal_right", "procedure", "informational"})


def aggregate_answer(
    claims: list[dict[str, Any]], missing_required_facts: list[dict[str, Any]]
) -> str:
    """Apply a conservative, provisional answer-level precedence table.

    Contradictions take precedence over abstentions. Until a tenant-reviewed
    materiality policy exists, any contradiction and any missing required fact
    are treated as material. No numerical risk score is inferred here.
    """
    if not isinstance(claims, list) or not isinstance(missing_required_facts, list):
        raise ValueError("Claims and missing required facts must be arrays.")
    verdicts = []
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("verdict"), str) or claim["verdict"] not in CLAIM_VERDICTS:
            raise ValueError("Each claim must have a recognized verdict.")
        materiality = claim.get("materiality")
        if materiality is not None and (not isinstance(materiality, str) or materiality not in MATERIALITIES):
            raise ValueError("Claim materiality is not recognized.")
        verdicts.append(claim["verdict"])
    for finding in missing_required_facts:
        if (not isinstance(finding, dict) or not isinstance(finding.get("materiality"), str) or
            finding["materiality"] not in MATERIALITIES or
            any(not isinstance(finding.get(field), str) or not finding[field].strip() for field in ("fact", "clause"))):
            raise ValueError("Each missing required fact must have a recognized materiality.")
    if not verdicts:
        return "NEEDS_REVIEW"
    if "CONTRADICTED" in verdicts:
        return "POLICY_VIOLATION"
    if "ABSTAIN" in verdicts:
        return "NEEDS_REVIEW"
    if missing_required_facts or any(verdict in {"CONDITION_OMITTED", "UNSUPPORTED", "OFF_TOPIC"} for verdict in verdicts):
        return "PARTIALLY_GROUNDED"
    return "GROUNDED"
