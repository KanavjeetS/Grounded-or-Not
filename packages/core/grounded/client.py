"""Typed HTTP clients for the Grounded or Not verification API."""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Mapping
from datetime import date, datetime, timezone
from functools import lru_cache
import json
from importlib.resources import files
from pathlib import Path
from re import fullmatch
from typing import Any, Literal, NotRequired, TypedDict, cast
from urllib.parse import urlsplit, urlunsplit

from jsonschema import Draft202012Validator, FormatChecker

from .contracts import (
    ActiveGuardrailRequest,
    ActiveGuardrailResponse,
    GuardrailResponse,
    GroundedVerificationReport,
    GroundedVerificationRequest,
    validate_action_analysis_request,
    validate_action_analysis_response,
    validate_report,
)
from .impact_contract import validate_impact_review


@lru_cache(maxsize=1)
def _policy_test_request_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("policy-tests-run-request.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


@lru_cache(maxsize=1)
def _evaluation_response_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("evaluation-response.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _validate_policy_test_request(payload: dict[str, Any]) -> None:
    errors = sorted(_policy_test_request_validator().iter_errors(payload),
                    key=lambda error: list(map(str, error.absolute_path)))
    if errors:
        error = errors[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid policy test request at {location}: {error.message}")


class GroundedAPIError(RuntimeError):
    """An HTTP error returned by the Grounded API."""

    def __init__(
        self, status_code: int, detail: object, request_id: str | None = None, retry_after: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.detail = detail
        self.request_id = request_id
        self.retry_after = retry_after
        message = f"Grounded API returned HTTP {status_code}"
        if detail is not None:
            message += f": {detail}"
        if request_id:
            message += f" (request ID: {request_id})"
        super().__init__(message)


class GroundedProtocolError(RuntimeError):
    """The API response was not valid JSON matching the shared report contract."""


class GroundedTransportError(RuntimeError):
    """The HTTP client could not complete a request to the Grounded API."""


class GroundedReplayInputs(TypedDict):
    """Exact inputs accepted by the local replay endpoint."""

    answer: str
    policy: str
    question: NotRequired[str]
    conversation: NotRequired[list["GroundedConversationTurn"]]
    customer_context: NotRequired[dict[str, Any]]
    use_tier_a_decomposer: NotRequired[bool]


class GroundedActiveReplayInputs(TypedDict):
    """Original request and signed publication identity for historical replay."""

    answer: str
    resolved_at: str
    publication_hash: str
    snapshot_id: str
    question: NotRequired[str]
    conversation: NotRequired[list["GroundedConversationTurn"]]
    customer_context: NotRequired[dict[str, Any]]
    use_tier_a_decomposer: NotRequired[bool]


class GroundedConversationTurn(TypedDict):
    """One caller-provided turn retained for deterministic local replay."""

    role: Literal["user", "assistant"]
    content: str


class GroundedActionAnalysisRequest(TypedDict):
    """Structured action request for the draft-rule analysis endpoint."""

    snapshot: dict[str, Any]
    rules: dict[str, Any]
    subject: str
    action: str
    object: str
    customer_context: NotRequired[dict[str, Any] | None]
    as_of: NotRequired[str | None]
    assumptions: NotRequired[list[dict[str, Any]]]
    favorable_open_exceptions: NotRequired[bool]
    required_exception_ids: NotRequired[list[str] | None]
    assume_exceptions_absent: NotRequired[list[str] | None]
    assumption_alternatives: NotRequired[list[list[dict[str, Any]]] | None]


class GroundedReplayResult(TypedDict):
    """Integrity result from a same-pipeline local replay."""

    schema_version: Literal["0.1"]
    expected_hash: str
    actual_hash: str
    matched: bool
    pipeline: str
    scope: Literal["local_current_pipeline", "historical_signed_publication"]
    degraded: bool
    replica_guarantee_verified: Literal[False]
    resolved_at: NotRequired[str]
    publication_hash: NotRequired[str]
    snapshot_id: NotRequired[str]


def _base_url(value: str) -> str:
    if not value.strip():
        raise ValueError("base_url must not be empty")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base_url must use http or https")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain a query string or fragment")
    path = parsed.path.rstrip("/") + "/"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _request_payload(request: GroundedVerificationRequest | Mapping[str, Any]) -> dict[str, Any]:
    model = GroundedVerificationRequest.model_validate(request)
    return model.model_dump(mode="json", exclude_none=True)


def _active_guardrail_payload(
    answer: str, question: str, customer_context: Mapping[str, Any] | None,
    conversation: list[Mapping[str, str]] | None, use_tier_a_decomposer: bool | None,
    resolved_at: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"answer": answer, "question": question}
    if customer_context is not None:
        payload["customer_context"] = dict(customer_context)
    if conversation is not None:
        payload["conversation"] = [dict(turn) for turn in conversation]
    if use_tier_a_decomposer is not None:
        payload["use_tier_a_decomposer"] = use_tier_a_decomposer
    if resolved_at is not None:
        payload["resolved_at"] = resolved_at
    return ActiveGuardrailRequest.model_validate(payload).model_dump(mode="json", exclude_none=True)


def _action_analysis_payload(request: GroundedActionAnalysisRequest | Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise ValueError("Action analysis request must be an object.")
    allowed = {
        "snapshot", "rules", "subject", "action", "object", "customer_context", "as_of", "assumptions",
        "favorable_open_exceptions", "required_exception_ids", "assume_exceptions_absent", "assumption_alternatives",
    }
    if set(request) - allowed:
        raise ValueError("Action analysis request has unsupported fields.")
    if (not isinstance(request.get("snapshot"), Mapping) or not isinstance(request.get("rules"), Mapping)
            or any(not isinstance(request.get(field), str) or not request[field].strip()
                   for field in ("subject", "action", "object"))):
        raise ValueError("Action analysis needs snapshot and rules objects and nonempty subject, action, and object strings.")
    context = request.get("customer_context")
    if context is not None and not isinstance(context, Mapping):
        raise ValueError("Action analysis customer_context must be an object or null.")
    if "as_of" in request and request["as_of"] is not None and not isinstance(request["as_of"], str):
        raise ValueError("Action analysis as_of must be a string or null.")
    assumptions = request.get("assumptions", [])
    if not isinstance(assumptions, list) or any(not isinstance(item, Mapping) for item in assumptions):
        raise ValueError("Action analysis assumptions must be an array of objects.")
    if "favorable_open_exceptions" in request and type(request["favorable_open_exceptions"]) is not bool:
        raise ValueError("Action analysis favorable_open_exceptions must be a boolean.")
    for field in ("required_exception_ids", "assume_exceptions_absent"):
        identifiers = request.get(field)
        if identifiers is not None and (not isinstance(identifiers, list) or any(not isinstance(item, str) for item in identifiers)):
            raise ValueError(f"Action analysis {field} must be an array of strings or null.")
    alternatives = request.get("assumption_alternatives")
    if alternatives is not None and (
        not isinstance(alternatives, list) or not alternatives
        or any(not isinstance(group, list) or not group or any(not isinstance(item, Mapping) for item in group)
               for group in alternatives)
    ):
        raise ValueError("Action analysis assumption_alternatives must be a nonempty array of nonempty object arrays or null.")
    return validate_action_analysis_request(dict(request))


def _evaluation_payload(suite_yaml: str, gates_yaml: str | None) -> dict[str, str]:
    if not isinstance(suite_yaml, str) or not suite_yaml.strip() or len(suite_yaml) > 2_000_000:
        raise ValueError("suite_yaml must be a non-empty string of at most 2,000,000 characters.")
    payload = {"suite": suite_yaml}
    if gates_yaml is not None:
        if not isinstance(gates_yaml, str) or not gates_yaml.strip() or len(gates_yaml) > 100_000:
            raise ValueError("gates_yaml must be a non-empty string of at most 100,000 characters.")
        payload["gates"] = gates_yaml
    return payload


def _snapshot_review_payload(
    snapshot: Mapping[str, Any], rules: Mapping[str, Any], answer: str, *, action: str | None,
    index_path: str | None, include_models: bool, bindings: list[Mapping[str, Any]] | None,
    customer_context: Mapping[str, Any] | None, as_of: str | None,
) -> dict[str, Any]:
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 100_000:
        raise ValueError("answer must be a non-empty string of at most 100,000 characters.")
    if type(include_models) is not bool:
        raise ValueError("include_models must be a boolean.")
    if bindings is not None and (not isinstance(bindings, list) or len(bindings) > 8):
        raise ValueError("bindings must be an array of at most eight objects.")
    payload: dict[str, Any] = {
        "snapshot": _policy_store_object(snapshot, "Snapshot"),
        "rules": _policy_store_object(rules, "Rules"),
        "answer": answer,
        "include_models": include_models,
    }
    if action is not None:
        if not action.strip() or len(action) > 500:
            raise ValueError("action must be non-empty and at most 500 characters.")
        payload["action"] = action
    if index_path is not None:
        if not index_path.strip() or len(index_path) > 4096:
            raise ValueError("index_path must be non-empty and at most 4,096 characters.")
        payload["index_path"] = index_path
    if bindings is not None:
        payload["bindings"] = [_policy_store_object(binding, "Binding") for binding in bindings]
    if customer_context is not None:
        payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
    if as_of is not None:
        if not as_of.strip() or len(as_of) > 10:
            raise ValueError("as_of must be non-empty and at most 10 characters.")
        payload["as_of"] = as_of
    return payload


def _adjudication_payload(
    left: Mapping[str, Any], right: Mapping[str, Any], adjudicator_id: str,
    decisions: list[Mapping[str, Any]], answer_decisions: list[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    if not isinstance(adjudicator_id, str) or not adjudicator_id.strip() or len(adjudicator_id) > 100:
        raise ValueError("adjudicator_id must be non-empty and at most 100 characters.")
    if not isinstance(decisions, list) or len(decisions) > 100_000:
        raise ValueError("decisions must be an array of at most 100,000 objects.")
    if answer_decisions is not None and (not isinstance(answer_decisions, list) or len(answer_decisions) > 100_000):
        raise ValueError("answer_decisions must be an array of at most 100,000 objects.")
    return {
        "left": _policy_store_object(left, "Left review"),
        "right": _policy_store_object(right, "Right review"),
        "adjudicator_id": adjudicator_id,
        "decisions": [_policy_store_object(item, "Adjudication decision") for item in decisions],
        "answer_decisions": [_policy_store_object(item, "Answer adjudication decision")
                             for item in (answer_decisions or [])],
    }


def _parse_action_analysis(response: Any) -> dict[str, Any]:
    _raise_for_status(response)
    try:
        body = response.json()
    except ValueError as error:
        raise GroundedProtocolError("Grounded API returned invalid JSON from /v1/action-analysis") from error
    try:
        return cast(dict[str, Any], validate_action_analysis_response(body))
    except (ValueError, TypeError) as error:
        raise GroundedProtocolError(f"Grounded API action analysis response does not match its schema: {error}") from error


def _replay_request_payload(request: GroundedReplayInputs | Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise ValueError("Replay request must be an object.")
    allowed = {
        "answer", "policy", "question", "customer_context", "conversation", "use_tier_a_decomposer",
    }
    unexpected = set(request) - allowed
    if unexpected:
        raise ValueError("Replay request has unsupported fields.")
    answer = request.get("answer")
    policy = request.get("policy")
    if not isinstance(answer, str) or not answer or not isinstance(policy, str) or not policy:
        raise ValueError("Replay request needs non-empty string answer and policy fields.")
    verification_request: dict[str, Any] = {
        "answer": answer,
        "policy_set": policy,
        "question": request.get("question", ""),
    }
    for field in ("customer_context", "conversation", "use_tier_a_decomposer"):
        if field in request:
            verification_request[field] = request[field]
    model = GroundedVerificationRequest.model_validate(verification_request)
    payload = model.model_dump(mode="json", exclude_none=True)
    payload["policy"] = payload.pop("policy_set")
    return payload


def _replay_report_payload(report: GroundedVerificationReport | Mapping[str, Any]) -> dict[str, Any]:
    candidate = report.model_dump(mode="json") if isinstance(report, GroundedVerificationReport) else report
    return validate_report(candidate).model_dump(mode="json", exclude_unset=True)


def _active_replay_payload(
    report: GroundedVerificationReport | Mapping[str, Any],
    request: GroundedActiveReplayInputs | Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    report_payload = _replay_report_payload(report)
    if not isinstance(request, Mapping):
        raise ValueError("Active replay inputs must be an object.")
    allowed = {
        "answer", "question", "resolved_at", "publication_hash", "snapshot_id", "conversation",
        "customer_context", "use_tier_a_decomposer",
    }
    if set(request) - allowed:
        raise ValueError("Active replay inputs contain unsupported fields.")
    answer = request.get("answer")
    question = request.get("question", "")
    resolved_at = request.get("resolved_at")
    publication_hash = request.get("publication_hash")
    snapshot_id = request.get("snapshot_id")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 100_000:
        raise ValueError("Active replay answer must be non-empty and at most 100,000 characters.")
    if not isinstance(question, str) or len(question) > 100_000:
        raise ValueError("Active replay question must be a string of at most 100,000 characters.")
    if not isinstance(resolved_at, str) or not resolved_at.strip():
        raise ValueError("Active replay needs the signed publication's resolved_at timestamp.")
    try:
        parsed_timestamp = datetime.fromisoformat(resolved_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("Active replay resolved_at must be an ISO timestamp.") from error
    if parsed_timestamp.tzinfo is None:
        raise ValueError("Active replay resolved_at must include a timezone.")
    if not isinstance(publication_hash, str) or fullmatch(r"sha256:[0-9a-f]{64}", publication_hash) is None:
        raise ValueError("Active replay publication_hash must be a SHA-256 identity.")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip() or len(snapshot_id) > 200:
        raise ValueError("Active replay snapshot_id must be non-empty and at most 200 characters.")
    payload: dict[str, Any] = {
        "report": report_payload, "answer": answer, "question": question, "resolved_at": resolved_at,
        "publication_hash": publication_hash, "snapshot_id": snapshot_id,
    }
    for field in ("conversation", "customer_context"):
        if field in request:
            payload[field] = request[field]
    if "use_tier_a_decomposer" in request:
        if type(request["use_tier_a_decomposer"]) is not bool:
            raise ValueError("Active replay use_tier_a_decomposer must be a boolean.")
        payload["use_tier_a_decomposer"] = request["use_tier_a_decomposer"]
    ActiveGuardrailRequest.model_validate({
        name: payload[name] for name in
        ("answer", "question", "conversation", "customer_context", "use_tier_a_decomposer")
        if name in payload
    })
    return payload, {
        "publication_hash": publication_hash, "snapshot_id": snapshot_id, "resolved_at": resolved_at,
    }


def _policy_bundle_payload(
    snapshot: Mapping[str, Any], rules: Mapping[str, Any], as_of: str | None,
    require_source_coverage_review: bool = False,
) -> dict[str, Any]:
    if not isinstance(snapshot, Mapping) or not isinstance(rules, Mapping):
        raise ValueError("Policy snapshot and rules must be JSON objects.")
    payload: dict[str, Any] = {"snapshot": dict(snapshot), "rules": dict(rules)}
    if type(require_source_coverage_review) is not bool:
        raise ValueError("require_source_coverage_review must be a boolean.")
    if require_source_coverage_review:
        payload["require_source_coverage_review"] = True
    if as_of is not None:
        if not isinstance(as_of, str) or not as_of.strip():
            raise ValueError("as_of must be a non-empty date string when supplied.")
        payload["as_of"] = as_of
    return payload


def _clause_span_payload(
    snapshot: Mapping[str, Any], rules: Mapping[str, Any], clause_id: str, start: int, end: int,
) -> dict[str, Any]:
    if not isinstance(snapshot, Mapping) or not isinstance(rules, Mapping):
        raise ValueError("Policy snapshot and rules must be JSON objects.")
    if not isinstance(clause_id, str) or not clause_id.strip():
        raise ValueError("clause_id must be a non-empty string.")
    if type(start) is not int or type(end) is not int or start < 0 or end <= start:
        raise ValueError("start and end must be integer offsets with 0 <= start < end.")
    return {"snapshot": dict(snapshot), "rules": dict(rules), "clause_id": clause_id, "start": start, "end": end}


def _parse_clause_span_response(response: Any) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/policy-clause-span")
    snapshot, rules = result.get("snapshot"), result.get("rules")
    if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("snapshot_id"), str)
            or not isinstance(snapshot.get("clauses"), list)
            or not isinstance(rules, dict) or not isinstance(rules.get("rules"), list)):
        raise GroundedProtocolError("Clause span response must contain a valid snapshot and rules bundle")
    return {"snapshot": snapshot, "rules": rules}


def _parse_policy_test_run_response(response: Any, snapshot_id: str) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/policy-tests/run")
    summary, cases = result.get("summary"), result.get("results")
    if (result.get("schema_version") != "0.1" or result.get("snapshot_id") != snapshot_id
            or not isinstance(result.get("suite_hash"), str)
            or fullmatch(r"sha256:[0-9a-f]{64}", result["suite_hash"]) is None
            or not isinstance(result.get("status"), str) or result["status"] not in {"PASS", "FAIL"}
            or type(result.get("publication_gate_passed")) is not bool
            or result.get("reviewer_identities_authenticated") is not False
            or result.get("coverage_verified") is not False
            or result.get("registry_review_verified") is not False
            or result.get("natural_language_coverage") is not False
            or not isinstance(summary, dict) or not isinstance(cases, list)):
        raise GroundedProtocolError("Policy test run response does not match its contract")
    if any(type(summary.get(field)) is not int for field in ("total", "passed", "failed")):
        raise GroundedProtocolError("Policy test run summary contains invalid counts")
    if any(summary[field] < 0 for field in ("total", "passed", "failed")):
        raise GroundedProtocolError("Policy test run summary contains negative counts")
    if (summary["total"] != len(cases) or summary["passed"] + summary["failed"] != summary["total"]
            or summary["failed"] != sum(isinstance(item, dict) and item.get("status") == "FAIL" for item in cases)
            or result["status"] != ("PASS" if summary["failed"] == 0 else "FAIL")
            or result["publication_gate_passed"] is not (summary["failed"] == 0)):
        raise GroundedProtocolError("Policy test run status and summary do not agree")
    for item in cases:
        if (not isinstance(item, dict) or not isinstance(item.get("case_id"), str)
                or not isinstance(item.get("expected_diagnostic_verdict"), str)
                or not isinstance(item.get("observed_diagnostic_verdict"), str)
                or not isinstance(item.get("status"), str) or item["status"] not in {"PASS", "FAIL"}
                or item["status"] != ("PASS" if item["expected_diagnostic_verdict"] == item["observed_diagnostic_verdict"] else "FAIL")
                or not isinstance(item.get("reviewer_ids"), list)
                or any(not isinstance(reviewer, str) or not reviewer for reviewer in item["reviewer_ids"])
                or len(item["reviewer_ids"]) != 2 or len(set(item["reviewer_ids"])) != 2
                or (item.get("adjudicated") is True and (not isinstance(item.get("adjudicator_id"), str)
                                                          or not item["adjudicator_id"]
                                                          or item["adjudicator_id"] in item["reviewer_ids"]))
                or (item.get("adjudicated") is False and item.get("adjudicator_id") is not None)
                or type(item.get("adjudicated")) is not bool):
            raise GroundedProtocolError("Policy test run contains an invalid case result")
    return result


def _parse_object_response(response: Any, endpoint: str) -> dict[str, Any]:
    _raise_for_status(response)
    try:
        result = response.json()
    except ValueError as error:
        raise GroundedProtocolError(f"Grounded API returned invalid JSON from {endpoint}") from error
    if not isinstance(result, dict):
        raise GroundedProtocolError(f"Grounded API response from {endpoint} must be a JSON object")
    return result


def _parse_evaluation_response(response: Any) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/eval")
    errors = sorted(_evaluation_response_validator().iter_errors(result),
                    key=lambda error: list(map(str, error.absolute_path)))
    if errors:
        error = errors[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise GroundedProtocolError(f"Invalid evaluation response at {location}: {error.message}")
    return result


def _parse_prepared_approval(response: Any) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/approval-message")
    for field in ("bundle_hash", "merkle_root"):
        if not isinstance(result.get(field), str) or not fullmatch(r"sha256:[0-9a-f]{64}", result[field]):
            raise GroundedProtocolError(f"Approval response contains an invalid {field}")
    message = result.get("message_base64")
    if not isinstance(message, str):
        raise GroundedProtocolError("Approval response does not contain a base64 message")
    try:
        if not base64.b64decode(message, validate=True):
            raise ValueError("empty message")
    except (binascii.Error, ValueError) as error:
        raise GroundedProtocolError("Approval response contains invalid base64 message bytes") from error
    return result


def _parse_policy_publication(response: Any) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/policy-publication")
    for field in ("publication_hash", "bundle_hash", "merkle_root"):
        if not isinstance(result.get(field), str) or not fullmatch(r"sha256:[0-9a-f]{64}", result[field]):
            raise GroundedProtocolError(f"Publication response contains an invalid {field}")
    return result


def _parse_publication_verification(response: Any) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/policy-publication/verify")
    if result.get("valid") is not True or not isinstance(result.get("publication_hash"), str):
        raise GroundedProtocolError("Publication verification response is not valid")
    if not fullmatch(r"sha256:[0-9a-f]{64}", result["publication_hash"]):
        raise GroundedProtocolError("Publication verification response contains an invalid publication hash")
    reviewers = result.get("reviewers")
    if (not isinstance(reviewers, list) or len(reviewers) < 2
            or any(not isinstance(item, str) or not item for item in reviewers)
            or len(set(reviewers)) != len(reviewers)):
        raise GroundedProtocolError("Publication verification response contains invalid reviewer IDs")
    return result


def _policy_store_object(value: Mapping[str, Any], name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a JSON object.")
    return dict(value)


def _impact_review_projection(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a candidate artifact and retain only fields accepted by the store."""
    review = validate_impact_review(dict(value))
    return {key: review[key] for key in ("schema_version", "snapshot_id", "diagnostics_truncated", "dependencies")
            if key in review}


def _parse_impact_review_receipt(response: Any, snapshot_id: str) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews")
    if (result.get("schema_version") != "0.1" or result.get("snapshot_id") != snapshot_id
            or not isinstance(result.get("digest"), str)
            or fullmatch(r"sha256:[0-9a-f]{64}", result["digest"]) is None
            or type(result.get("inserted")) is not bool):
        raise GroundedProtocolError("Impact review receipt does not match its contract")
    return result


def _parse_impact_review_list(response: Any, snapshot_id: str) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews")
    reviews = result.get("reviews")
    if (result.get("schema_version") != "0.1" or result.get("snapshot_id") != snapshot_id
            or type(result.get("count")) is not int or not isinstance(reviews, list)
            or result["count"] != len(reviews) or len(reviews) > 1000
            or result.get("coverage_verified") is not False):
        raise GroundedProtocolError("Impact review list does not match its contract")
    try:
        validated = [_impact_review_projection(review) for review in reviews]
    except (ValueError, TypeError) as error:
        raise GroundedProtocolError("Impact review list contains an invalid artifact") from error
    if any(review["snapshot_id"] != snapshot_id for review in validated):
        raise GroundedProtocolError("Impact review list contains a different snapshot identity")
    return {**result, "reviews": validated}


def _impact_retention_params(before: datetime, limit: int) -> dict[str, Any]:
    if not isinstance(before, datetime) or before.tzinfo is None or before.utcoffset() is None:
        raise ValueError("before must be a timezone-aware datetime.")
    if type(limit) is not int or not 1 <= limit <= 10_000:
        raise ValueError("limit must be an integer from 1 to 10000.")
    cutoff = before.astimezone(timezone.utc)
    if cutoff >= datetime.now(timezone.utc):
        raise ValueError("before must be in the past.")
    return {"before": cutoff.isoformat(timespec="microseconds").replace("+00:00", "Z"), "limit": limit}


def _parse_impact_review_delete(response: Any, before: datetime, limit: int) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews")
    deleted = result.get("deleted")
    if (result.get("schema_version") != "0.1" or type(deleted) is not int or not 0 <= deleted <= limit
            or type(result.get("audit_recorded")) is not bool
            or result["audit_recorded"] is not (deleted > 0) or not isinstance(result.get("cutoff"), str)):
        raise GroundedProtocolError("Impact review retention response does not match its contract")
    try:
        cutoff = datetime.fromisoformat(result["cutoff"].replace("Z", "+00:00"))
    except ValueError as error:
        raise GroundedProtocolError("Impact review retention response has an invalid cutoff") from error
    if cutoff.tzinfo is None or cutoff.astimezone(timezone.utc) != before.astimezone(timezone.utc):
        raise GroundedProtocolError("Impact review retention response changed the cutoff")
    return result


def _impact_hold_reason(reason: str) -> str:
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
        raise ValueError("reason must contain 1–500 non-whitespace characters.")
    return reason.strip()


def _parse_impact_hold_receipt(response: Any, digest: str, *, held: bool | None = None) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews/holds")
    if (result.get("schema_version") != "0.1" or result.get("digest") != digest
            or type(result.get("held")) is not bool or (held is not None and result["held"] is not held)
            or not isinstance(result.get("reason"), str) or not 1 <= len(result["reason"]) <= 500
            or not isinstance(result.get("actor"), str) or not 1 <= len(result["actor"]) <= 128
            or not isinstance(result.get("occurred_at"), str) or type(result.get("changed")) is not bool):
        raise GroundedProtocolError("Impact review legal hold response does not match its contract")
    return result


def _parse_impact_hold_list(response: Any, limit: int) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews/holds")
    holds = result.get("holds")
    if (result.get("schema_version") != "0.1" or not isinstance(holds, list) or len(holds) > limit
            or type(result.get("count")) is not int or result["count"] != len(holds)):
        raise GroundedProtocolError("Impact review legal hold list does not match its contract")
    for hold in holds:
        if (not isinstance(hold, Mapping) or hold.get("held") is not True
                or not isinstance(hold.get("digest"), str)
                or fullmatch(r"sha256:[0-9a-f]{64}", hold["digest"]) is None
                or not isinstance(hold.get("reason"), str) or not isinstance(hold.get("actor"), str)
                or not isinstance(hold.get("occurred_at"), str)):
            raise GroundedProtocolError("Impact review legal hold list contains an invalid entry")
    return result


def _parse_impact_hold_audit(response: Any, limit: int) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews/holds/audit")
    events = result.get("events")
    if (result.get("schema_version") != "0.1" or not isinstance(events, list) or len(events) > limit
            or type(result.get("count")) is not int or result["count"] != len(events)):
        raise GroundedProtocolError("Impact review hold audit does not match its contract")
    if any(not isinstance(event, Mapping) or fullmatch(r"sha256:[0-9a-f]{64}", str(event.get("digest", ""))) is None
           or event.get("action") not in {"placed", "released"}
           or not isinstance(event.get("reason"), str) or not isinstance(event.get("actor"), str)
           or not isinstance(event.get("occurred_at"), str) for event in events):
        raise GroundedProtocolError("Impact review hold audit contains an invalid event")
    return result


def _parse_impact_retention_audit(response: Any, limit: int) -> dict[str, Any]:
    result = _parse_object_response(response, "/v1/impact-reviews/retention/audit")
    events = result.get("events")
    if (result.get("schema_version") != "0.1" or not isinstance(events, list) or len(events) > limit
            or type(result.get("count")) is not int or result["count"] != len(events)):
        raise GroundedProtocolError("Impact review retention audit does not match its contract")
    if any(not isinstance(event, Mapping) or fullmatch(r"sha256:[0-9a-f]{64}", str(event.get("digest", ""))) is None
           or not isinstance(event.get("snapshot_id"), str) or not event["snapshot_id"]
           or not isinstance(event.get("recorded_at"), str) or not isinstance(event.get("deleted_at"), str)
           for event in events):
        raise GroundedProtocolError("Impact review retention audit contains an invalid event")
    return result


def _idempotency_headers(value: str | None) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, str) or not fullmatch(r"[A-Za-z0-9._~-]{1,128}", value):
        raise ValueError("idempotency_key must contain 1–128 URL-safe characters.")
    return {"Idempotency-Key": value}


class GroundedClient:
    """Synchronous API client. Install with ``pip install 'grounded-or-not[sdk]'``."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        headers: Mapping[str, str] | None = None,
        transport: Any = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        try:
            import httpx
        except ImportError as error:
            raise RuntimeError("The SDK client requires httpx; install 'grounded-or-not[sdk]'.") from error
        self._base_url = _base_url(base_url)
        self._http = httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            headers=dict(headers or {}),
            transport=transport,
        )

    def get_auth_identity(self) -> dict[str, Any]:
        """Return the authenticated API identity for routing and audit attribution."""
        try:
            response = self._http.get("v1/auth/identity")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        result = _parse_object_response(response, "/v1/auth/identity")
        if (result.get("schema_version") != "0.1" or not isinstance(result.get("tenant_id"), str)
                or fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", result["tenant_id"]) is None
                or type(result.get("tenant_scoped")) is not bool
                or result.get("auth_mode") not in {"local", "shared_key", "tenant_key", "oidc"}
                or not isinstance(result.get("key_id"), str) or not isinstance(result.get("scopes"), list)
                or any(not isinstance(scope, str) for scope in result["scopes"])
                or (result.get("expires_at") is not None and not isinstance(result.get("expires_at"), str))
                or type(result.get("idempotency_enabled")) is not bool):
            raise GroundedProtocolError("Authenticated API identity does not match its contract")
        return result

    def verify(
        self, request: GroundedVerificationRequest | Mapping[str, Any]
    ) -> GroundedVerificationReport:
        """Verify one answer and validate the response against report schema v2."""
        try:
            response = self._http.post("v1/verify", json=_request_payload(request))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_report(response)

    def guardrail(
        self, request: GroundedVerificationRequest | Mapping[str, Any]
    ) -> dict[str, Any]:
        """Request a provisional buffered delivery decision and validated report."""
        payload = _request_payload(request)
        payload["mode"] = "inline"
        try:
            response = self._http.post("v1/guardrail", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_guardrail_response(response)

    def guardrail_active(
        self, answer: str, *, question: str = "", customer_context: Mapping[str, Any] | None = None,
        conversation: list[Mapping[str, str]] | None = None, use_tier_a_decomposer: bool | None = None,
        resolved_at: str | None = None,
    ) -> dict[str, Any]:
        """Verify using the tenant's trusted active signed policy publication."""
        payload = _active_guardrail_payload(answer, question, customer_context, conversation, use_tier_a_decomposer, resolved_at)
        try:
            response = self._http.post("v1/guardrail/active", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_active_guardrail_response(response, expected_resolved_at=resolved_at)

    def submit_batch(self, path: str | Path, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Submit a bounded JSON Lines file and return its initial durable status."""
        source = Path(path)
        if source.suffix.lower() not in {".jsonl", ".ndjson"}:
            raise ValueError("Batch input must use the .jsonl or .ndjson extension.")
        try:
            size = source.stat().st_size
            if size > 8 * 1024 * 1024:
                raise ValueError("Batch input must not exceed 8 MiB.")
            with source.open("rb") as stream:
                response = self._http.post(
                    "v1/batches", files={"file": (source.name, stream, "application/x-ndjson")},
                    headers=_idempotency_headers(idempotency_key),
                )
        except ValueError:
            raise
        except (OSError, self._http_error_type()) as error:
            if isinstance(error, self._http_error_type()):
                raise GroundedTransportError(f"Grounded API request failed: {error}") from error
            raise ValueError(f"Unable to read batch input: {error}") from error
        return _parse_object_response(response, "/v1/batches")

    def list_batches(self, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """List this credential's retained verification batches."""
        if not 1 <= limit <= 100 or not 0 <= offset <= 100_000:
            raise ValueError("Batch list limit must be 1–100 and offset must be 0–100000.")
        try:
            response = self._http.get("v1/batches", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/batches")

    def get_batch(self, batch_id: str) -> dict[str, Any]:
        """Read one tenant-owned batch status."""
        return self._batch_request("GET", batch_id)

    def get_batch_items(self, batch_id: str, *, limit: int = 10, offset: int = 0) -> dict[str, Any]:
        """Read a bounded page of tenant-owned batch results."""
        if not 1 <= limit <= 10 or not 0 <= offset <= 500:
            raise ValueError("Batch item limit must be 1–10 and offset must be 0–500.")
        return self._batch_request("GET", batch_id, suffix=f"/items?limit={limit}&offset={offset}")

    def cancel_batch(self, batch_id: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Request cancellation between verification items."""
        return self._batch_request("POST", batch_id, suffix="/cancel", idempotency_key=idempotency_key)

    def delete_batch(self, batch_id: str, *, idempotency_key: str | None = None) -> None:
        """Delete a terminal batch from the active store."""
        response = self._batch_http("DELETE", batch_id, idempotency_key=idempotency_key)
        _raise_for_status(response)

    def _batch_request(
        self, method: str, batch_id: str, *, suffix: str = "", idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        response = self._batch_http(method, batch_id, suffix=suffix, idempotency_key=idempotency_key)
        return _parse_object_response(response, "/v1/batches")

    def _batch_http(
        self, method: str, batch_id: str, *, suffix: str = "", idempotency_key: str | None = None,
    ) -> Any:
        if not isinstance(batch_id, str) or not fullmatch(r"[0-9a-f]{32}", batch_id):
            raise ValueError("batch_id must be a 32-character lowercase hexadecimal ID.")
        try:
            return self._http.request(
                method, f"v1/batches/{batch_id}{suffix}", headers=_idempotency_headers(idempotency_key),
            )
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error

    def analyze_action(
        self, request: GroundedActionAnalysisRequest | Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run structured draft-rule analysis; this does not verify natural-language answers."""
        payload = _action_analysis_payload(request)
        try:
            response = self._http.post("v1/action-analysis", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_action_analysis(response)

    def evaluate_suite(self, suite_yaml: str, *, gates_yaml: str | None = None) -> dict[str, Any]:
        """Evaluate a YAML suite through the API; metrics are descriptive, not release evidence by themselves."""
        try:
            response = self._http.post("v1/eval", json=_evaluation_payload(suite_yaml, gates_yaml))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_evaluation_response(response)

    def review_snapshot(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], answer: str, *, action: str | None = None,
        index_path: str | None = None, include_models: bool = False,
        bindings: list[Mapping[str, Any]] | None = None, customer_context: Mapping[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Prepare provisional snapshot-bound evidence; this endpoint does not assign verdicts."""
        payload = _snapshot_review_payload(snapshot, rules, answer, action=action, index_path=index_path,
                                           include_models=include_models, bindings=bindings,
                                           customer_context=customer_context, as_of=as_of)
        try:
            response = self._http.post("v1/snapshot-review", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/snapshot-review")

    def save_impact_review(self, review: Mapping[str, Any]) -> dict[str, Any]:
        """Persist candidate-only dependencies for later diffs in this API tenant."""
        payload = _impact_review_projection(review)
        try:
            response = self._http.post("v1/impact-reviews", json={"review": payload})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_review_receipt(response, payload["snapshot_id"])

    def list_impact_reviews(self, snapshot_id: str) -> dict[str, Any]:
        """Load tenant-scoped candidate dependencies for one snapshot identity."""
        if not isinstance(snapshot_id, str) or not 1 <= len(snapshot_id) <= 200:
            raise ValueError("snapshot_id must contain 1–200 characters.")
        try:
            response = self._http.get("v1/impact-reviews", params={"snapshot_id": snapshot_id})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_review_list(response, snapshot_id)

    def delete_impact_reviews_before(self, before: datetime, *, limit: int = 1000) -> dict[str, Any]:
        """Delete one bounded page of older tenant reviews and retain audit metadata."""
        params = _impact_retention_params(before, limit)
        try:
            response = self._http.delete("v1/impact-reviews", params=params)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_review_delete(response, before, limit)

    def list_impact_review_holds(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("limit or offset is outside the supported range.")
        try:
            response = self._http.get("v1/impact-reviews/holds", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_list(response, limit)

    def list_impact_review_hold_audit(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("limit or offset is outside the supported range.")
        try:
            response = self._http.get("v1/impact-reviews/holds/audit", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_audit(response, limit)

    def list_impact_review_retention_audit(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("limit or offset is outside the supported range.")
        try:
            response = self._http.get("v1/impact-reviews/retention/audit", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_retention_audit(response, limit)

    def place_impact_review_hold(self, digest: str, reason: str) -> dict[str, Any]:
        if not isinstance(digest, str) or fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
            raise ValueError("digest must be a lowercase SHA-256 digest.")
        try:
            response = self._http.post("v1/impact-reviews/holds", json={"digest": digest, "reason": _impact_hold_reason(reason)})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_receipt(response, digest, held=True)

    def release_impact_review_hold(self, digest: str, reason: str) -> dict[str, Any]:
        if not isinstance(digest, str) or fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
            raise ValueError("digest must be a lowercase SHA-256 digest.")
        try:
            response = self._http.post(f"v1/impact-reviews/holds/{digest}/release", json={"reason": _impact_hold_reason(reason)})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_receipt(response, digest, held=False)

    def compare_reviews(self, left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
        """Compare two supplied reviewer artifacts; reviewer identity is not authenticated."""
        payload = {"left": _policy_store_object(left, "Left review"),
                   "right": _policy_store_object(right, "Right review")}
        try:
            response = self._http.post("v1/review-agreement", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/review-agreement")

    def adjudicate_reviews(
        self, left: Mapping[str, Any], right: Mapping[str, Any], adjudicator_id: str,
        decisions: list[Mapping[str, Any]], *, answer_decisions: list[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Create an integrity-checked adjudication artifact; the supplied identity is not authenticated."""
        payload = _adjudication_payload(left, right, adjudicator_id, decisions, answer_decisions)
        try:
            response = self._http.post("v1/review-adjudication", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        artifact = _parse_object_response(response, "/v1/review-adjudication")
        verification = self.verify_review_adjudication(artifact)
        if verification.get("artifact_sha256") != artifact.get("artifact_sha256"):
            raise GroundedProtocolError("Adjudication artifact did not match its integrity verification response")
        return artifact

    def verify_review_adjudication(self, artifact: Mapping[str, Any]) -> dict[str, Any]:
        """Verify adjudication artifact integrity; this does not authenticate its author."""
        try:
            response = self._http.post("v1/review-adjudication/verify", json={
                "artifact": _policy_store_object(artifact, "Adjudication artifact"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        result = _parse_object_response(response, "/v1/review-adjudication/verify")
        if (result.get("valid") is not True or result.get("authenticity_verified") is not False
                or not isinstance(result.get("artifact_sha256"), str)
                or not fullmatch(r"sha256:[0-9a-f]{64}", result["artifact_sha256"])):
            raise GroundedProtocolError("Adjudication verification response does not match the integrity-only contract")
        return result

    def prepare_approval_message(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], *, as_of: str | None = None,
        require_source_coverage_review: bool = False,
    ) -> dict[str, Any]:
        """Prepare canonical policy bytes for external reviewer signing."""
        payload = _policy_bundle_payload(snapshot, rules, as_of, require_source_coverage_review)
        try:
            response = self._http.post("v1/approval-message", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_prepared_approval(response)

    def adjust_policy_clause_span(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], clause_id: str, start: int, end: int,
    ) -> dict[str, Any]:
        """Adjust a clause source span while preserving snapshot and citation integrity."""
        payload = _clause_span_payload(snapshot, rules, clause_id, start, end)
        try:
            response = self._http.post("v1/policy-clause-span", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_clause_span_response(response)

    def run_policy_tests(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], registry: Mapping[str, Any],
        candidate_suite: Mapping[str, Any], *, customer_context: Mapping[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Run a two-reviewer structured policy test suite; reviewer identities are not authenticated."""
        if not all(isinstance(item, Mapping) for item in (snapshot, rules, registry, candidate_suite)):
            raise ValueError("Snapshot, rules, registry, and candidate suite must be JSON objects.")
        if customer_context is not None and not isinstance(customer_context, Mapping):
            raise ValueError("customer_context must be a JSON object.")
        payload: dict[str, Any] = {
            "snapshot": dict(snapshot), "rules": dict(rules), "registry": dict(registry),
            "candidate_suite": dict(candidate_suite),
            "customer_context": dict(customer_context) if customer_context is not None else {},
            "as_of": as_of,
        }
        if as_of is not None and (not isinstance(as_of, str) or not as_of.strip()):
            raise ValueError("as_of must be a non-empty date string when supplied.")
        _validate_policy_test_request(payload)
        snapshot_id = snapshot.get("snapshot_id")
        if not isinstance(snapshot_id, str):
            raise ValueError("Snapshot must contain a string snapshot_id.")
        try:
            response = self._http.post("v1/policy-tests/run", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_policy_test_run_response(response, snapshot_id)

    def verify_publication(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify a signed policy publication against a caller-trusted public keyring."""
        if not isinstance(publication, Mapping) or not isinstance(keyring, Mapping):
            raise ValueError("Publication and keyring must be JSON objects.")
        try:
            response = self._http.post(
                "v1/policy-publication/verify", json={"publication": dict(publication), "keyring": dict(keyring)},
            )
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_publication_verification(response)

    def create_policy_publication_proof(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any],
        kind: Literal["clause", "rule", "claim_binding"], item_id: str,
    ) -> dict[str, Any]:
        """Create and verify an inclusion proof against a signed publication."""
        if kind not in {"clause", "rule", "claim_binding"} or not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("Proof kind and item_id must identify a clause, rule, or claim binding.")
        payload = {"publication": _policy_store_object(publication, "Publication"),
                   "keyring": _policy_store_object(keyring, "Keyring"), "kind": kind, "item_id": item_id}
        try:
            response = self._http.post("v1/policy-publication/proof", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        envelope = _parse_object_response(response, "/v1/policy-publication/proof")
        proof = envelope.get("proof")
        if (envelope.get("publication_hash") != publication.get("publication_hash")
                or envelope.get("merkle_root") != publication.get("merkle_root")
                or not isinstance(proof, dict) or proof.get("kind") != kind or proof.get("item_id") != item_id):
            raise GroundedProtocolError("Inclusion proof response does not match the requested publication item")
        verification = self.verify_policy_publication_proof(publication, keyring, proof)
        if verification.get("valid") is not True:
            raise GroundedProtocolError("Inclusion proof did not verify against the signed publication")
        return envelope

    def verify_policy_publication_proof(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any], proof: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify an inclusion path against the authenticated publication root."""
        payload = {"publication": _policy_store_object(publication, "Publication"),
                   "keyring": _policy_store_object(keyring, "Keyring"),
                   "proof": _policy_store_object(proof, "Inclusion proof")}
        try:
            response = self._http.post("v1/policy-publication/proof/verify", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        result = _parse_object_response(response, "/v1/policy-publication/proof/verify")
        if (result.get("valid") is not True
                or result.get("publication_hash") != publication.get("publication_hash")
                or result.get("merkle_root") != publication.get("merkle_root")
                or result.get("kind") != proof.get("kind") or result.get("item_id") != proof.get("item_id")):
            raise GroundedProtocolError("Inclusion proof verification response does not match the publication item")
        return result

    def create_policy_publication(
        self,
        snapshot: Mapping[str, Any],
        rules: Mapping[str, Any],
        approvals: Mapping[str, Any],
        keyring: Mapping[str, Any],
        *,
        as_of: str | None = None,
        registry: Mapping[str, Any] | None = None,
        candidate_suite: Mapping[str, Any] | None = None,
        customer_context: Mapping[str, Any] | None = None,
        require_source_coverage_review: bool = False,
    ) -> dict[str, Any]:
        """Create a signed publication and independently verify its returned envelope."""
        if not isinstance(approvals, Mapping) or not isinstance(keyring, Mapping):
            raise ValueError("Approvals and keyring must be JSON objects.")
        payload = _policy_bundle_payload(snapshot, rules, as_of, require_source_coverage_review)
        payload.update({"approvals": dict(approvals), "keyring": dict(keyring)})
        if (registry is None) != (candidate_suite is None):
            raise ValueError("registry and candidate_suite must be supplied together for the reviewed test gate.")
        if customer_context is not None and registry is None:
            raise ValueError("customer_context for policy tests requires registry and candidate_suite.")
        if registry is not None and candidate_suite is not None:
            payload["registry"] = _policy_store_object(registry, "Registry")
            payload["candidate_suite"] = _policy_store_object(candidate_suite, "Reviewed candidate suite")
            if customer_context is not None:
                payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
        try:
            response = self._http.post("v1/policy-publication", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        publication = _parse_policy_publication(response)
        verified = self.verify_publication(publication, keyring)
        if verified["publication_hash"] != publication["publication_hash"]:
            raise GroundedProtocolError("Created publication did not match its independent verification response")
        return publication

    def install_policy_publication(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any], *, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Install and activate a signed publication in the configured local policy store."""
        payload = {"publication": _policy_store_object(publication, "Publication"),
                   "keyring": _policy_store_object(keyring, "Keyring")}
        try:
            response = self._http.post("v1/policy-store/install", json=payload,
                                       headers=_idempotency_headers(idempotency_key))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/install")

    def inspect_policy_store(self, keyring: Mapping[str, Any]) -> dict[str, Any]:
        """Verify and return the configured local policy-store history."""
        try:
            response = self._http.post("v1/policy-store/inspect", json={"keyring": _policy_store_object(keyring, "Keyring")})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/inspect")

    def backup_policy_store(self, keyring: Mapping[str, Any]) -> dict[str, Any]:
        """Export a signature-verified backup of the configured policy store."""
        try:
            response = self._http.post("v1/policy-store/backup", json={"keyring": _policy_store_object(keyring, "Keyring")})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/backup")

    def create_policy_store_anchor(self, anchor_date: str, keyring: Mapping[str, Any]) -> dict[str, Any]:
        """Create a signed-publication-verified checkpoint for a completed UTC day."""
        try:
            parsed_date = date.fromisoformat(anchor_date)
        except (TypeError, ValueError) as error:
            raise ValueError("anchor_date must use canonical YYYY-MM-DD format.") from error
        if parsed_date.isoformat() != anchor_date:
            raise ValueError("anchor_date must use canonical YYYY-MM-DD format.")
        try:
            response = self._http.post("v1/policy-store/anchor", json={
                "anchor_date": anchor_date, "keyring": _policy_store_object(keyring, "Keyring"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/anchor")

    def verify_policy_store_anchor(
        self, anchor: Mapping[str, Any], keyring: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify an externally retained daily checkpoint against policy history."""
        try:
            response = self._http.post("v1/policy-store/anchor/verify", json={
                "anchor": _policy_store_object(anchor, "Policy store anchor"),
                "keyring": _policy_store_object(keyring, "Keyring"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/anchor/verify")

    def restore_policy_store(
        self, backup: Mapping[str, Any], keyring: Mapping[str, Any], *, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Stage a verified backup in the API's separately configured recovery directory."""
        payload = {"backup": _policy_store_object(backup, "Policy store backup"),
                   "keyring": _policy_store_object(keyring, "Keyring")}
        try:
            response = self._http.post("v1/policy-store/restore", json=payload,
                                       headers=_idempotency_headers(idempotency_key))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/restore")

    def activate_policy_publication(
        self, publication_hash: str, keyring: Mapping[str, Any], *, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Roll back or activate an already installed publication by content hash."""
        if not isinstance(publication_hash, str) or not fullmatch(r"sha256:[0-9a-f]{64}", publication_hash):
            raise ValueError("publication_hash must be a sha256 content hash.")
        try:
            response = self._http.post("v1/policy-store/activate", json={
                "publication_hash": publication_hash, "keyring": _policy_store_object(keyring, "Keyring"),
            }, headers=_idempotency_headers(idempotency_key))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/activate")

    def resolve_policy_publication(
        self, timestamp: str, keyring: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Resolve the authenticated publication active at a historical UTC timestamp."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise ValueError("timestamp must be a non-empty UTC timestamp.")
        try:
            response = self._http.post("v1/policy-store/resolve", json={
                "timestamp": timestamp, "keyring": _policy_store_object(keyring, "Keyring"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/resolve")

    def diagnose_published_claim(
        self,
        timestamp: str,
        keyring: Mapping[str, Any],
        claim: Mapping[str, Any],
        registry: Mapping[str, Any],
        *,
        customer_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Diagnose a claim against the signed policy active at a historical instant."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise ValueError("timestamp must be a non-empty UTC timestamp.")
        payload: dict[str, Any] = {
            "timestamp": timestamp, "keyring": _policy_store_object(keyring, "Keyring"),
            "claim": _policy_store_object(claim, "Claim"), "registry": _policy_store_object(registry, "Registry"),
        }
        if customer_context is not None:
            payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
        try:
            response = self._http.post("v1/policy-store/claim-diagnostic", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/claim-diagnostic")

    def diagnose_published_phrase(
        self,
        timestamp: str,
        keyring: Mapping[str, Any],
        answer: str,
        *,
        customer_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Diagnose an exact phrase binding in the signed policy active at a historical instant."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise ValueError("timestamp must be a non-empty UTC timestamp.")
        if not isinstance(answer, str) or not answer.strip() or len(answer) > 100_000:
            raise ValueError("answer must be non-empty and at most 100000 characters.")
        payload: dict[str, Any] = {
            "timestamp": timestamp, "keyring": _policy_store_object(keyring, "Keyring"), "answer": answer,
        }
        if customer_context is not None:
            payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
        try:
            response = self._http.post("v1/policy-store/phrase-diagnostic", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/phrase-diagnostic")

    def replay(
        self,
        report: GroundedVerificationReport | Mapping[str, Any],
        request: GroundedReplayInputs | Mapping[str, Any],
    ) -> GroundedReplayResult:
        """Replay an exact report locally and compare its canonical identity."""
        report_payload = _replay_report_payload(report)
        provenance = report_payload.get("provenance")
        if not isinstance(provenance, Mapping) or not isinstance(provenance.get("report_hash"), str):
            raise ValueError("Replay report must include its canonical report hash.")
        payload = {"report": report_payload, "request": _replay_request_payload(request)}
        try:
            response = self._http.post("v1/replay", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_replay_result(response, payload["report"])

    def replay_active(
        self,
        report: GroundedVerificationReport | Mapping[str, Any],
        request: GroundedActiveReplayInputs | Mapping[str, Any],
    ) -> GroundedReplayResult:
        """Replay against the tenant's signature-checked historical active publication."""
        payload, identity = _active_replay_payload(report, request)
        try:
            response = self._http.post("v1/replay/active", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_replay_result(
            response, payload["report"], expected_scope="historical_signed_publication", identity=identity,
        )

    def health_ready(self) -> dict[str, Any]:
        """Return the service readiness document; readiness does not imply production readiness."""
        try:
            response = self._http.get("health/ready")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        _raise_for_status(response)
        try:
            result = response.json()
        except ValueError as error:
            raise GroundedProtocolError("Grounded API returned invalid JSON from /health/ready") from error
        if not isinstance(result, dict):
            raise GroundedProtocolError("Grounded API readiness response must be a JSON object")
        return result

    def health_live(self) -> dict[str, str]:
        """Return the API process liveness document."""
        try:
            response = self._http.get("health/live")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_liveness(response)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GroundedClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _http_error_type() -> type[Exception]:
        import httpx

        return httpx.HTTPError


class AsyncGroundedClient:
    """Async API client with the same validation and error behavior as ``GroundedClient``."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        headers: Mapping[str, str] | None = None,
        transport: Any = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        try:
            import httpx
        except ImportError as error:
            raise RuntimeError("The SDK client requires httpx; install 'grounded-or-not[sdk]'.") from error
        self._base_url = _base_url(base_url)
        self._http = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers=dict(headers or {}),
            transport=transport,
        )

    async def get_auth_identity(self) -> dict[str, Any]:
        """Return the authenticated API identity for routing and audit attribution."""
        try:
            response = await self._http.get("v1/auth/identity")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        result = _parse_object_response(response, "/v1/auth/identity")
        if (result.get("schema_version") != "0.1" or not isinstance(result.get("tenant_id"), str)
                or fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", result["tenant_id"]) is None
                or type(result.get("tenant_scoped")) is not bool
                or result.get("auth_mode") not in {"local", "shared_key", "tenant_key", "oidc"}
                or not isinstance(result.get("key_id"), str) or not isinstance(result.get("scopes"), list)
                or any(not isinstance(scope, str) for scope in result["scopes"])
                or (result.get("expires_at") is not None and not isinstance(result.get("expires_at"), str))
                or type(result.get("idempotency_enabled")) is not bool):
            raise GroundedProtocolError("Authenticated API identity does not match its contract")
        return result

    async def verify(
        self, request: GroundedVerificationRequest | Mapping[str, Any]
    ) -> GroundedVerificationReport:
        try:
            response = await self._http.post("v1/verify", json=_request_payload(request))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_report(response)

    async def guardrail(
        self, request: GroundedVerificationRequest | Mapping[str, Any]
    ) -> dict[str, Any]:
        """Request a provisional buffered delivery decision and validated report."""
        payload = _request_payload(request)
        payload["mode"] = "inline"
        try:
            response = await self._http.post("v1/guardrail", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_guardrail_response(response)

    async def guardrail_active(
        self, answer: str, *, question: str = "", customer_context: Mapping[str, Any] | None = None,
        conversation: list[Mapping[str, str]] | None = None, use_tier_a_decomposer: bool | None = None,
        resolved_at: str | None = None,
    ) -> dict[str, Any]:
        """Verify using the tenant's trusted active signed policy publication."""
        payload = _active_guardrail_payload(answer, question, customer_context, conversation, use_tier_a_decomposer, resolved_at)
        try:
            response = await self._http.post("v1/guardrail/active", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_active_guardrail_response(response, expected_resolved_at=resolved_at)

    async def analyze_action(
        self, request: GroundedActionAnalysisRequest | Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run structured draft-rule analysis; this does not verify natural-language answers."""
        payload = _action_analysis_payload(request)
        try:
            response = await self._http.post("v1/action-analysis", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_action_analysis(response)

    async def evaluate_suite(self, suite_yaml: str, *, gates_yaml: str | None = None) -> dict[str, Any]:
        """Evaluate a YAML suite through the API; metrics are descriptive, not release evidence by themselves."""
        try:
            response = await self._http.post("v1/eval", json=_evaluation_payload(suite_yaml, gates_yaml))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_evaluation_response(response)

    async def review_snapshot(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], answer: str, *, action: str | None = None,
        index_path: str | None = None, include_models: bool = False,
        bindings: list[Mapping[str, Any]] | None = None, customer_context: Mapping[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Prepare provisional snapshot-bound evidence; this endpoint does not assign verdicts."""
        payload = _snapshot_review_payload(snapshot, rules, answer, action=action, index_path=index_path,
                                           include_models=include_models, bindings=bindings,
                                           customer_context=customer_context, as_of=as_of)
        try:
            response = await self._http.post("v1/snapshot-review", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/snapshot-review")

    async def save_impact_review(self, review: Mapping[str, Any]) -> dict[str, Any]:
        """Persist candidate-only dependencies for later diffs in this API tenant."""
        payload = _impact_review_projection(review)
        try:
            response = await self._http.post("v1/impact-reviews", json={"review": payload})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_review_receipt(response, payload["snapshot_id"])

    async def list_impact_reviews(self, snapshot_id: str) -> dict[str, Any]:
        """Load tenant-scoped candidate dependencies for one snapshot identity."""
        if not isinstance(snapshot_id, str) or not 1 <= len(snapshot_id) <= 200:
            raise ValueError("snapshot_id must contain 1–200 characters.")
        try:
            response = await self._http.get("v1/impact-reviews", params={"snapshot_id": snapshot_id})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_review_list(response, snapshot_id)

    async def delete_impact_reviews_before(self, before: datetime, *, limit: int = 1000) -> dict[str, Any]:
        """Delete one bounded page of older tenant reviews and retain audit metadata."""
        params = _impact_retention_params(before, limit)
        try:
            response = await self._http.delete("v1/impact-reviews", params=params)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_review_delete(response, before, limit)

    async def list_impact_review_holds(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("limit or offset is outside the supported range.")
        try:
            response = await self._http.get("v1/impact-reviews/holds", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_list(response, limit)

    async def list_impact_review_hold_audit(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("limit or offset is outside the supported range.")
        try:
            response = await self._http.get("v1/impact-reviews/holds/audit", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_audit(response, limit)

    async def list_impact_review_retention_audit(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise ValueError("limit or offset is outside the supported range.")
        try:
            response = await self._http.get("v1/impact-reviews/retention/audit", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_retention_audit(response, limit)

    async def place_impact_review_hold(self, digest: str, reason: str) -> dict[str, Any]:
        if not isinstance(digest, str) or fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
            raise ValueError("digest must be a lowercase SHA-256 digest.")
        try:
            response = await self._http.post("v1/impact-reviews/holds", json={"digest": digest, "reason": _impact_hold_reason(reason)})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_receipt(response, digest, held=True)

    async def release_impact_review_hold(self, digest: str, reason: str) -> dict[str, Any]:
        if not isinstance(digest, str) or fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
            raise ValueError("digest must be a lowercase SHA-256 digest.")
        try:
            response = await self._http.post(f"v1/impact-reviews/holds/{digest}/release", json={"reason": _impact_hold_reason(reason)})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_impact_hold_receipt(response, digest, held=False)

    async def compare_reviews(self, left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
        """Compare two supplied reviewer artifacts; reviewer identity is not authenticated."""
        payload = {"left": _policy_store_object(left, "Left review"),
                   "right": _policy_store_object(right, "Right review")}
        try:
            response = await self._http.post("v1/review-agreement", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/review-agreement")

    async def adjudicate_reviews(
        self, left: Mapping[str, Any], right: Mapping[str, Any], adjudicator_id: str,
        decisions: list[Mapping[str, Any]], *, answer_decisions: list[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Create an integrity-checked adjudication artifact; the supplied identity is not authenticated."""
        payload = _adjudication_payload(left, right, adjudicator_id, decisions, answer_decisions)
        try:
            response = await self._http.post("v1/review-adjudication", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        artifact = _parse_object_response(response, "/v1/review-adjudication")
        verification = await self.verify_review_adjudication(artifact)
        if verification.get("artifact_sha256") != artifact.get("artifact_sha256"):
            raise GroundedProtocolError("Adjudication artifact did not match its integrity verification response")
        return artifact

    async def verify_review_adjudication(self, artifact: Mapping[str, Any]) -> dict[str, Any]:
        """Verify adjudication artifact integrity; this does not authenticate its author."""
        try:
            response = await self._http.post("v1/review-adjudication/verify", json={
                "artifact": _policy_store_object(artifact, "Adjudication artifact"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        result = _parse_object_response(response, "/v1/review-adjudication/verify")
        if (result.get("valid") is not True or result.get("authenticity_verified") is not False
                or not isinstance(result.get("artifact_sha256"), str)
                or not fullmatch(r"sha256:[0-9a-f]{64}", result["artifact_sha256"])):
            raise GroundedProtocolError("Adjudication verification response does not match the integrity-only contract")
        return result

    async def prepare_approval_message(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], *, as_of: str | None = None,
        require_source_coverage_review: bool = False,
    ) -> dict[str, Any]:
        """Prepare canonical policy bytes for external reviewer signing."""
        payload = _policy_bundle_payload(snapshot, rules, as_of, require_source_coverage_review)
        try:
            response = await self._http.post("v1/approval-message", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_prepared_approval(response)

    async def adjust_policy_clause_span(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], clause_id: str, start: int, end: int,
    ) -> dict[str, Any]:
        """Adjust a clause source span while preserving snapshot and citation integrity."""
        payload = _clause_span_payload(snapshot, rules, clause_id, start, end)
        try:
            response = await self._http.post("v1/policy-clause-span", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_clause_span_response(response)

    async def run_policy_tests(
        self, snapshot: Mapping[str, Any], rules: Mapping[str, Any], registry: Mapping[str, Any],
        candidate_suite: Mapping[str, Any], *, customer_context: Mapping[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Run a two-reviewer structured policy test suite; reviewer identities are not authenticated."""
        if not all(isinstance(item, Mapping) for item in (snapshot, rules, registry, candidate_suite)):
            raise ValueError("Snapshot, rules, registry, and candidate suite must be JSON objects.")
        if customer_context is not None and not isinstance(customer_context, Mapping):
            raise ValueError("customer_context must be a JSON object.")
        payload: dict[str, Any] = {
            "snapshot": dict(snapshot), "rules": dict(rules), "registry": dict(registry),
            "candidate_suite": dict(candidate_suite),
            "customer_context": dict(customer_context) if customer_context is not None else {},
            "as_of": as_of,
        }
        if as_of is not None and (not isinstance(as_of, str) or not as_of.strip()):
            raise ValueError("as_of must be a non-empty date string when supplied.")
        _validate_policy_test_request(payload)
        snapshot_id = snapshot.get("snapshot_id")
        if not isinstance(snapshot_id, str):
            raise ValueError("Snapshot must contain a string snapshot_id.")
        try:
            response = await self._http.post("v1/policy-tests/run", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_policy_test_run_response(response, snapshot_id)

    async def verify_publication(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify a signed policy publication against a caller-trusted public keyring."""
        if not isinstance(publication, Mapping) or not isinstance(keyring, Mapping):
            raise ValueError("Publication and keyring must be JSON objects.")
        try:
            response = await self._http.post(
                "v1/policy-publication/verify", json={"publication": dict(publication), "keyring": dict(keyring)},
            )
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_publication_verification(response)

    async def create_policy_publication_proof(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any],
        kind: Literal["clause", "rule", "claim_binding"], item_id: str,
    ) -> dict[str, Any]:
        """Create and verify an inclusion proof against a signed publication."""
        if kind not in {"clause", "rule", "claim_binding"} or not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("Proof kind and item_id must identify a clause, rule, or claim binding.")
        payload = {"publication": _policy_store_object(publication, "Publication"),
                   "keyring": _policy_store_object(keyring, "Keyring"), "kind": kind, "item_id": item_id}
        try:
            response = await self._http.post("v1/policy-publication/proof", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        envelope = _parse_object_response(response, "/v1/policy-publication/proof")
        proof = envelope.get("proof")
        if (envelope.get("publication_hash") != publication.get("publication_hash")
                or envelope.get("merkle_root") != publication.get("merkle_root")
                or not isinstance(proof, dict) or proof.get("kind") != kind or proof.get("item_id") != item_id):
            raise GroundedProtocolError("Inclusion proof response does not match the requested publication item")
        verification = await self.verify_policy_publication_proof(publication, keyring, proof)
        if verification.get("valid") is not True:
            raise GroundedProtocolError("Inclusion proof did not verify against the signed publication")
        return envelope

    async def verify_policy_publication_proof(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any], proof: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify an inclusion path against the authenticated publication root."""
        payload = {"publication": _policy_store_object(publication, "Publication"),
                   "keyring": _policy_store_object(keyring, "Keyring"),
                   "proof": _policy_store_object(proof, "Inclusion proof")}
        try:
            response = await self._http.post("v1/policy-publication/proof/verify", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        result = _parse_object_response(response, "/v1/policy-publication/proof/verify")
        if (result.get("valid") is not True
                or result.get("publication_hash") != publication.get("publication_hash")
                or result.get("merkle_root") != publication.get("merkle_root")
                or result.get("kind") != proof.get("kind") or result.get("item_id") != proof.get("item_id")):
            raise GroundedProtocolError("Inclusion proof verification response does not match the publication item")
        return result

    async def create_policy_publication(
        self,
        snapshot: Mapping[str, Any],
        rules: Mapping[str, Any],
        approvals: Mapping[str, Any],
        keyring: Mapping[str, Any],
        *,
        as_of: str | None = None,
        registry: Mapping[str, Any] | None = None,
        candidate_suite: Mapping[str, Any] | None = None,
        customer_context: Mapping[str, Any] | None = None,
        require_source_coverage_review: bool = False,
    ) -> dict[str, Any]:
        """Create a signed publication and independently verify its returned envelope."""
        if not isinstance(approvals, Mapping) or not isinstance(keyring, Mapping):
            raise ValueError("Approvals and keyring must be JSON objects.")
        payload = _policy_bundle_payload(snapshot, rules, as_of, require_source_coverage_review)
        payload.update({"approvals": dict(approvals), "keyring": dict(keyring)})
        if (registry is None) != (candidate_suite is None):
            raise ValueError("registry and candidate_suite must be supplied together for the reviewed test gate.")
        if customer_context is not None and registry is None:
            raise ValueError("customer_context for policy tests requires registry and candidate_suite.")
        if registry is not None and candidate_suite is not None:
            payload["registry"] = _policy_store_object(registry, "Registry")
            payload["candidate_suite"] = _policy_store_object(candidate_suite, "Reviewed candidate suite")
            if customer_context is not None:
                payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
        try:
            response = await self._http.post("v1/policy-publication", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        publication = _parse_policy_publication(response)
        verified = await self.verify_publication(publication, keyring)
        if verified["publication_hash"] != publication["publication_hash"]:
            raise GroundedProtocolError("Created publication did not match its independent verification response")
        return publication

    async def install_policy_publication(
        self, publication: Mapping[str, Any], keyring: Mapping[str, Any], *, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Install and activate a signed publication in the configured local policy store."""
        payload = {"publication": _policy_store_object(publication, "Publication"),
                   "keyring": _policy_store_object(keyring, "Keyring")}
        try:
            response = await self._http.post("v1/policy-store/install", json=payload,
                                             headers=_idempotency_headers(idempotency_key))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/install")

    async def inspect_policy_store(self, keyring: Mapping[str, Any]) -> dict[str, Any]:
        """Verify and return the configured local policy-store history."""
        try:
            response = await self._http.post("v1/policy-store/inspect", json={"keyring": _policy_store_object(keyring, "Keyring")})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/inspect")

    async def backup_policy_store(self, keyring: Mapping[str, Any]) -> dict[str, Any]:
        """Export a signature-verified backup of the configured policy store."""
        try:
            response = await self._http.post("v1/policy-store/backup", json={"keyring": _policy_store_object(keyring, "Keyring")})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/backup")

    async def create_policy_store_anchor(self, anchor_date: str, keyring: Mapping[str, Any]) -> dict[str, Any]:
        """Create a signed-publication-verified checkpoint for a completed UTC day."""
        try:
            parsed_date = date.fromisoformat(anchor_date)
        except (TypeError, ValueError) as error:
            raise ValueError("anchor_date must use canonical YYYY-MM-DD format.") from error
        if parsed_date.isoformat() != anchor_date:
            raise ValueError("anchor_date must use canonical YYYY-MM-DD format.")
        try:
            response = await self._http.post("v1/policy-store/anchor", json={
                "anchor_date": anchor_date, "keyring": _policy_store_object(keyring, "Keyring"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/anchor")

    async def verify_policy_store_anchor(
        self, anchor: Mapping[str, Any], keyring: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify an externally retained daily checkpoint against policy history."""
        try:
            response = await self._http.post("v1/policy-store/anchor/verify", json={
                "anchor": _policy_store_object(anchor, "Policy store anchor"),
                "keyring": _policy_store_object(keyring, "Keyring"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/anchor/verify")

    async def restore_policy_store(
        self, backup: Mapping[str, Any], keyring: Mapping[str, Any], *, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Stage a verified backup in the API's separately configured recovery directory."""
        payload = {"backup": _policy_store_object(backup, "Policy store backup"),
                   "keyring": _policy_store_object(keyring, "Keyring")}
        try:
            response = await self._http.post("v1/policy-store/restore", json=payload,
                                             headers=_idempotency_headers(idempotency_key))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/restore")

    async def activate_policy_publication(
        self, publication_hash: str, keyring: Mapping[str, Any], *, idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Roll back or activate an already installed publication by content hash."""
        if not isinstance(publication_hash, str) or not fullmatch(r"sha256:[0-9a-f]{64}", publication_hash):
            raise ValueError("publication_hash must be a sha256 content hash.")
        try:
            response = await self._http.post("v1/policy-store/activate", json={
                "publication_hash": publication_hash, "keyring": _policy_store_object(keyring, "Keyring"),
            }, headers=_idempotency_headers(idempotency_key))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/activate")

    async def resolve_policy_publication(
        self, timestamp: str, keyring: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Resolve the authenticated publication active at a historical UTC timestamp."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise ValueError("timestamp must be a non-empty UTC timestamp.")
        try:
            response = await self._http.post("v1/policy-store/resolve", json={
                "timestamp": timestamp, "keyring": _policy_store_object(keyring, "Keyring"),
            })
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/resolve")

    async def diagnose_published_claim(
        self,
        timestamp: str,
        keyring: Mapping[str, Any],
        claim: Mapping[str, Any],
        registry: Mapping[str, Any],
        *,
        customer_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Diagnose a claim against the signed policy active at a historical instant."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise ValueError("timestamp must be a non-empty UTC timestamp.")
        payload: dict[str, Any] = {
            "timestamp": timestamp, "keyring": _policy_store_object(keyring, "Keyring"),
            "claim": _policy_store_object(claim, "Claim"), "registry": _policy_store_object(registry, "Registry"),
        }
        if customer_context is not None:
            payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
        try:
            response = await self._http.post("v1/policy-store/claim-diagnostic", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/claim-diagnostic")

    async def diagnose_published_phrase(
        self,
        timestamp: str,
        keyring: Mapping[str, Any],
        answer: str,
        *,
        customer_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Diagnose an exact phrase binding in the signed policy active at a historical instant."""
        if not isinstance(timestamp, str) or not timestamp.strip():
            raise ValueError("timestamp must be a non-empty UTC timestamp.")
        if not isinstance(answer, str) or not answer.strip() or len(answer) > 100_000:
            raise ValueError("answer must be non-empty and at most 100000 characters.")
        payload: dict[str, Any] = {
            "timestamp": timestamp, "keyring": _policy_store_object(keyring, "Keyring"), "answer": answer,
        }
        if customer_context is not None:
            payload["customer_context"] = _policy_store_object(customer_context, "Customer context")
        try:
            response = await self._http.post("v1/policy-store/phrase-diagnostic", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/policy-store/phrase-diagnostic")

    async def replay(
        self,
        report: GroundedVerificationReport | Mapping[str, Any],
        request: GroundedReplayInputs | Mapping[str, Any],
    ) -> GroundedReplayResult:
        """Replay an exact report locally and compare its canonical identity."""
        report_payload = _replay_report_payload(report)
        provenance = report_payload.get("provenance")
        if not isinstance(provenance, Mapping) or not isinstance(provenance.get("report_hash"), str):
            raise ValueError("Replay report must include its canonical report hash.")
        payload = {"report": report_payload, "request": _replay_request_payload(request)}
        try:
            response = await self._http.post("v1/replay", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_replay_result(response, payload["report"])

    async def replay_active(
        self,
        report: GroundedVerificationReport | Mapping[str, Any],
        request: GroundedActiveReplayInputs | Mapping[str, Any],
    ) -> GroundedReplayResult:
        """Replay against the tenant's signature-checked historical active publication."""
        payload, identity = _active_replay_payload(report, request)
        try:
            response = await self._http.post("v1/replay/active", json=payload)
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_replay_result(
            response, payload["report"], expected_scope="historical_signed_publication", identity=identity,
        )

    async def submit_batch(self, path: str | Path, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Submit a bounded JSON Lines file to the durable verification queue."""
        source = Path(path)
        if source.suffix.lower() not in {".jsonl", ".ndjson"}:
            raise ValueError("Batch input must use the .jsonl or .ndjson extension.")
        try:
            size = await asyncio.to_thread(lambda: source.stat().st_size)
            if size > 8 * 1024 * 1024:
                raise ValueError("Batch input must not exceed 8 MiB.")
            payload = await asyncio.to_thread(source.read_bytes)
            if len(payload) > 8 * 1024 * 1024:
                raise ValueError("Batch input must not exceed 8 MiB.")
            response = await self._http.post(
                "v1/batches", files={"file": (source.name, payload, "application/x-ndjson")},
                headers=_idempotency_headers(idempotency_key),
            )
        except ValueError:
            raise
        except (OSError, self._http_error_type()) as error:
            if isinstance(error, self._http_error_type()):
                raise GroundedTransportError(f"Grounded API request failed: {error}") from error
            raise ValueError(f"Unable to read batch input: {error}") from error
        return _parse_object_response(response, "/v1/batches")

    async def list_batches(self, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """List this credential's retained verification batches."""
        if not 1 <= limit <= 100 or not 0 <= offset <= 100_000:
            raise ValueError("Batch list limit must be 1–100 and offset must be 0–100000.")
        try:
            response = await self._http.get("v1/batches", params={"limit": limit, "offset": offset})
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_object_response(response, "/v1/batches")

    async def get_batch(self, batch_id: str) -> dict[str, Any]:
        """Read one tenant-owned batch status."""
        return await self._batch_request("GET", batch_id)

    async def get_batch_items(self, batch_id: str, *, limit: int = 10, offset: int = 0) -> dict[str, Any]:
        """Read a bounded page of tenant-owned batch results."""
        if not 1 <= limit <= 10 or not 0 <= offset <= 500:
            raise ValueError("Batch item limit must be 1–10 and offset must be 0–500.")
        return await self._batch_request("GET", batch_id, suffix=f"/items?limit={limit}&offset={offset}")

    async def cancel_batch(self, batch_id: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Request cancellation between verification items."""
        return await self._batch_request("POST", batch_id, suffix="/cancel", idempotency_key=idempotency_key)

    async def delete_batch(self, batch_id: str, *, idempotency_key: str | None = None) -> None:
        """Delete a terminal batch from the active store."""
        response = await self._batch_http("DELETE", batch_id, idempotency_key=idempotency_key)
        _raise_for_status(response)

    async def _batch_request(
        self, method: str, batch_id: str, *, suffix: str = "", idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        response = await self._batch_http(method, batch_id, suffix=suffix, idempotency_key=idempotency_key)
        return _parse_object_response(response, "/v1/batches")

    async def _batch_http(
        self, method: str, batch_id: str, *, suffix: str = "", idempotency_key: str | None = None,
    ) -> Any:
        if not isinstance(batch_id, str) or not fullmatch(r"[0-9a-f]{32}", batch_id):
            raise ValueError("batch_id must be a 32-character lowercase hexadecimal ID.")
        try:
            return await self._http.request(
                method, f"v1/batches/{batch_id}{suffix}", headers=_idempotency_headers(idempotency_key),
            )
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error

    async def health_ready(self) -> dict[str, Any]:
        try:
            response = await self._http.get("health/ready")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        _raise_for_status(response)
        try:
            result = response.json()
        except ValueError as error:
            raise GroundedProtocolError("Grounded API returned invalid JSON from /health/ready") from error
        if not isinstance(result, dict):
            raise GroundedProtocolError("Grounded API readiness response must be a JSON object")
        return result

    async def health_live(self) -> dict[str, str]:
        """Return the API process liveness document."""
        try:
            response = await self._http.get("health/live")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_liveness(response)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncGroundedClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    @staticmethod
    def _http_error_type() -> type[Exception]:
        import httpx

        return httpx.HTTPError


def _raise_for_status(response: Any) -> None:
    if response.is_success:
        return
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get("detail") if isinstance(body, dict) else response.text or None
    raise GroundedAPIError(
        response.status_code, detail, response.headers.get("x-request-id"), response.headers.get("retry-after"),
    )


def _parse_report(response: Any) -> GroundedVerificationReport:
    _raise_for_status(response)
    try:
        body = response.json()
        return validate_report(body)
    except (ValueError, TypeError) as error:
        raise GroundedProtocolError(f"Grounded API returned an invalid verification report: {error}") from error


def _parse_guardrail_response(response: Any) -> dict[str, Any]:
    """Validate the guardrail envelope, embedded report, and bounded action contract."""
    _raise_for_status(response)
    try:
        body = response.json()
        parsed = GuardrailResponse.model_validate(body)
        if (parsed.delivery.answer_verdict != parsed.report.answer_verdict
                or parsed.delivery.report_id != parsed.report.report_id):
            raise ValueError("delivery decision does not match the report contract")
        return parsed.model_dump(mode="json", exclude_unset=True)
    except (ValueError, TypeError) as error:
        raise GroundedProtocolError(f"Grounded API returned an invalid guardrail response: {error}") from error


def _parse_active_guardrail_response(
    response: Any, *, expected_resolved_at: str | None = None,
) -> dict[str, Any]:
    """Validate a signed-policy guardrail response and its publication identity."""
    _raise_for_status(response)
    try:
        body = response.json()
        parsed = ActiveGuardrailResponse.model_validate(body)
        if (parsed.delivery.answer_verdict != parsed.report.answer_verdict
                or parsed.delivery.report_id != parsed.report.report_id):
            raise ValueError("delivery decision does not match the report contract")
        if expected_resolved_at is not None:
            expected_time = datetime.fromisoformat(expected_resolved_at.replace("Z", "+00:00"))
            if expected_time.tzinfo is None or parsed.resolved_at != expected_time:
                raise ValueError("resolved_at does not match the requested policy activation instant")
        return parsed.model_dump(mode="json", exclude_unset=True)
    except (ValueError, TypeError) as error:
        raise GroundedProtocolError(f"Grounded API returned an invalid active-policy guardrail response: {error}") from error


def _parse_replay_result(
    response: Any,
    report: Mapping[str, Any],
    *,
    expected_scope: Literal["local_current_pipeline", "historical_signed_publication"] = "local_current_pipeline",
    identity: Mapping[str, str] | None = None,
) -> GroundedReplayResult:
    _raise_for_status(response)
    try:
        body = response.json()
    except ValueError as error:
        raise GroundedProtocolError("Grounded API returned invalid JSON from /v1/replay") from error
    if not isinstance(body, dict):
        raise GroundedProtocolError("Grounded API replay response must be a JSON object")
    valid = (
        body.get("schema_version") == "0.1"
        and isinstance(body.get("expected_hash"), str)
        and fullmatch(r"sha256:[0-9a-f]{64}", body["expected_hash"]) is not None
        and isinstance(body.get("actual_hash"), str)
        and fullmatch(r"sha256:[0-9a-f]{64}", body["actual_hash"]) is not None
        and type(body.get("matched")) is bool
        and isinstance(body.get("pipeline"), str)
        and bool(body["pipeline"])
        and body.get("scope") == expected_scope
        and type(body.get("degraded")) is bool
        and body.get("replica_guarantee_verified") is False
        and body.get("matched") == (body.get("expected_hash") == body.get("actual_hash"))
    )
    provenance = report.get("provenance")
    if not isinstance(provenance, Mapping):
        raise GroundedProtocolError("Replay report provenance is missing")
    valid = valid and (
        body.get("expected_hash") == provenance.get("report_hash")
        and body.get("pipeline") == provenance.get("pipeline")
        and body.get("degraded") == provenance.get("degraded")
    )
    if identity is not None:
        resolved_at = body.get("resolved_at")
        try:
            expected_time = datetime.fromisoformat(identity["resolved_at"].replace("Z", "+00:00"))
            actual_time = datetime.fromisoformat(resolved_at.replace("Z", "+00:00")) if isinstance(resolved_at, str) else None
        except ValueError:
            actual_time = None
            expected_time = None
        valid = valid and (
            body.get("publication_hash") == identity.get("publication_hash")
            and body.get("snapshot_id") == identity.get("snapshot_id")
            and expected_time is not None and actual_time == expected_time
        )
    if not valid:
        raise GroundedProtocolError("Grounded API replay response does not match the replay contract")
    return cast(GroundedReplayResult, body)


def _parse_liveness(response: Any) -> dict[str, str]:
    _raise_for_status(response)
    try:
        result = response.json()
    except ValueError as error:
        raise GroundedProtocolError("Grounded API returned invalid JSON from /health/live") from error
    if not isinstance(result, dict) or not isinstance(result.get("status"), str) or not isinstance(result.get("service"), str):
        raise GroundedProtocolError("Grounded API liveness response must contain string status and service fields")
    return {"status": result["status"], "service": result["service"]}
