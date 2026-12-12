"""Canonical report integrity and local replay for the current pipeline."""

from copy import deepcopy
from hashlib import sha256
from importlib.resources import files
import json
from typing import Any

import rfc8785
from jsonschema import Draft202012Validator


def canonical_report_bytes(report: dict[str, Any]) -> bytes:
    """Canonicalize decision content, excluding only named transient fields."""
    content = deepcopy(report)
    if not isinstance(content, dict) or not isinstance(content.get("provenance"), dict):
        raise ValueError("A report with provenance is required.")
    for field in ("timing", "timings"):
        content.pop(field, None)
    for field in ("report_hash", "trace_id"):
        content["provenance"].pop(field, None)
    try:
        return rfc8785.dumps(content)
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Report cannot be represented as canonical JSON.") from error


def report_hash(report: dict[str, Any]) -> str:
    return "sha256:" + sha256(canonical_report_bytes(report)).hexdigest()


def replay_report(report: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """Rerun explicit local inputs and compare hashes with an intact report."""
    from grounded.verifier import PIPELINE_VERSION, verify

    schema = json.loads(files("grounded").joinpath("report.schema.json").read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema).iter_errors(report))
    if errors:
        raise ValueError("Invalid report structure.")
    expected = report.get("provenance", {}).get("report_hash")
    if not isinstance(expected, str) or expected != report_hash(report):
        raise ValueError("Report hash is missing or does not match its content.")
    if report["provenance"].get("pipeline") != PIPELINE_VERSION:
        raise RuntimeError("The report's pipeline version is unavailable in this installation.")
    if not isinstance(request, dict) or set(request) - {
        "answer", "policy", "question", "customer_context", "conversation", "use_tier_a_decomposer",
        "policy_clause_ids",
    }:
        raise ValueError("Replay request has unsupported fields.")
    if not isinstance(request.get("answer"), str) or not isinstance(request.get("policy"), str):
        raise ValueError("Replay request needs string answer and policy fields.")
    if not isinstance(request.get("question", ""), str):
        raise ValueError("Replay question must be a string.")
    requested_tier_a = request.get("use_tier_a_decomposer")
    if requested_tier_a is not None and type(requested_tier_a) is not bool:
        raise ValueError("Replay use_tier_a_decomposer must be a boolean.")
    policy_clause_ids = request.get("policy_clause_ids")
    if policy_clause_ids is not None and (
        not isinstance(policy_clause_ids, list)
        or any(not isinstance(clause_id, str) or not clause_id.strip() for clause_id in policy_clause_ids)
    ):
        raise ValueError("Replay policy_clause_ids must be an array of nonempty strings.")
    models = report.get("provenance", {}).get("models")
    report_used_tier_a = isinstance(models, dict) and "tier_a_decomposer" in models
    if requested_tier_a is not None and requested_tier_a != report_used_tier_a:
        raise ValueError("Replay request parser mode does not match the report provenance.")
    actual = verify(request["answer"], request["policy"], request.get("question", ""),
                    customer_context=request.get("customer_context"), conversation=request.get("conversation"),
                    use_tier_a=report_used_tier_a, policy_clause_ids=policy_clause_ids)
    return {"schema_version": "0.1", "expected_hash": expected,
            "actual_hash": actual["provenance"]["report_hash"],
            "matched": expected == actual["provenance"]["report_hash"],
            "pipeline": PIPELINE_VERSION, "scope": "local_current_pipeline",
            "degraded": report["provenance"]["degraded"],
            "replica_guarantee_verified": False}
