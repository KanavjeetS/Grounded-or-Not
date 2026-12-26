"""Canonical report integrity and local replay for the current pipeline."""

from copy import deepcopy
from hashlib import sha256
from importlib.resources import files
import json
from typing import Any

import rfc8785
from jsonschema import Draft202012Validator

from grounded.contracts import validate_request


def validate_replay_inputs(
    request: object, *, policy_text: str | None = None, allow_policy: bool = True,
    allow_clause_ids: bool = True,
) -> dict[str, Any]:
    """Validate replay context through the shared request contract."""
    if not isinstance(request, dict):
        raise ValueError("Replay inputs must be a JSON object.")
    allowed = {"answer", "question", "customer_context", "conversation", "use_tier_a_decomposer"}
    if allow_policy:
        allowed.add("policy")
    if allow_clause_ids:
        allowed.add("policy_clause_ids")
    if set(request) - allowed:
        raise ValueError("Replay request has unsupported fields.")
    policy = request.get("policy", policy_text)
    if not isinstance(policy, str) or not policy:
        raise ValueError("Replay request needs a nonempty policy.")
    policy_clause_ids = request.get("policy_clause_ids")
    if policy_clause_ids is not None and (
        not isinstance(policy_clause_ids, list)
        or any(not isinstance(clause_id, str) or not clause_id.strip() for clause_id in policy_clause_ids)
        or len(policy_clause_ids) != len(set(policy_clause_ids))
    ):
        raise ValueError("Replay policy_clause_ids must be an array of unique nonempty strings.")
    contract_request = {
        key: value for key, value in request.items() if key not in {"policy", "policy_clause_ids"}
    }
    contract_request["policy_set"] = policy
    validated = validate_request(contract_request)
    result = validated.model_dump(exclude_none=True, exclude={"entailment_screen", "entailment_model_screen"})
    result["policy"] = result.pop("policy_set")
    if policy_clause_ids is not None:
        result["policy_clause_ids"] = policy_clause_ids
    return result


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
    request = validate_replay_inputs(request)
    from grounded.entailment import lexical_screen_stage, screen_verified_report

    recorded_models = report["provenance"].get("models") or {}
    used_screen = "entailment_stage" in recorded_models
    legacy_screen = used_screen and recorded_models["entailment_stage"] == lexical_screen_stage(legacy=True).identity
    from grounded.runtime_nli import PROFILE, FAILURE, runtime_model_screen

    identity = recorded_models.get("entailment_stage", "")
    model_screen = identity.startswith(f"entailment_stage_v1/screen/{PROFILE}/") and FAILURE not in identity
    if used_screen and not model_screen and not legacy_screen and identity != lexical_screen_stage().identity:
        raise RuntimeError("The recorded entailment stage is unavailable for deterministic runtime replay.")
    requested_tier_a = request.get("use_tier_a_decomposer")
    policy_clause_ids = request.get("policy_clause_ids")
    models = report.get("provenance", {}).get("models")
    report_used_tier_a = isinstance(models, dict) and "tier_a_decomposer" in models
    if requested_tier_a is not None and requested_tier_a != report_used_tier_a:
        raise ValueError("Replay request parser mode does not match the report provenance.")
    actual = verify(request["answer"], request["policy"], request.get("question", ""),
                    customer_context=request.get("customer_context"), conversation=request.get("conversation"),
                    use_tier_a=report_used_tier_a, policy_clause_ids=policy_clause_ids)
    if model_screen:
        actual = runtime_model_screen(actual)
        if actual["provenance"]["models"]["entailment_stage"] != identity:
            raise RuntimeError("The recorded local model runtime is unavailable for replay.")
    elif used_screen:
        actual = screen_verified_report(actual, legacy=legacy_screen)
    return {"schema_version": "0.1", "expected_hash": expected,
            "actual_hash": actual["provenance"]["report_hash"],
            "matched": expected == actual["provenance"]["report_hash"],
            "pipeline": PIPELINE_VERSION, "scope": "local_current_pipeline",
            "degraded": report["provenance"]["degraded"],
            "replica_guarantee_verified": False}
