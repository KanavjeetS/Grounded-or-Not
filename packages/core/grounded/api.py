"""Local development API for the shared verification pipeline."""

from collections.abc import Callable, Coroutine
import asyncio
from datetime import date, datetime, timezone
import hashlib
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from filelock import Timeout as PolicyStoreLockTimeout
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, model_validator
from starlette.responses import JSONResponse, Response
import json
import logging
import os
import re
import stat
import tempfile
from typing import Annotated, Any, Literal, cast
from uuid import uuid4
import yaml

from grounded.verifier import verify
from grounded.evidence import close_evidence
from grounded.policy import adjust_draft_clause_span, compile_text_policies, validate_draft_snapshot, validate_rules
from grounded.rule_validation import validate_rule_set
from grounded.source_citation_review import review_source_citations
from grounded.evaluation import evaluate_gates, evaluate_suite, validate_evaluation_response
from grounded.retrieval import search_index
from grounded.retrieval_evaluation import evaluate_retrieval
from grounded.action_reasoning import analyze_action
from grounded.claim_reasoning import diagnose_claim
from grounded.policy_test_generation import generate_policy_test_candidates, run_reviewed_policy_tests
from grounded.published_claim_diagnostic import diagnose_published_claim_at, diagnose_published_phrase_at
from grounded.replay import replay_report
from grounded.policy_diff import compare_snapshots
from grounded.impact_store import (
    delete_impact_reviews_before, list_impact_review_hold_audit, list_impact_review_holds,
    list_impact_review_retention_audit, load_impact_reviews,
    place_impact_review_hold, release_impact_review_hold, store_impact_review,
)
from grounded.impact_store_postgres import (
    delete_impact_reviews_before as delete_postgres_impact_reviews_before,
    list_impact_review_hold_audit as list_postgres_impact_review_hold_audit,
    list_impact_review_holds as list_postgres_impact_review_holds,
    list_impact_review_retention_audit as list_postgres_impact_review_retention_audit,
    load_impact_reviews as load_postgres_impact_reviews,
    place_impact_review_hold as place_postgres_impact_review_hold,
    release_impact_review_hold as release_postgres_impact_review_hold,
    store_impact_review as store_postgres_impact_review,
)
from grounded.grounding_diagnostic import LocalGroundingService, ModelUnavailable
from grounded.slot_validation import compare_durations
from grounded.ensemble_diagnostic import LocalNliService, diagnose_ensemble
from grounded.model_review import review_with_models
from grounded.snapshot_review import review_snapshot
from grounded.policy_signing import prepare_approval, create_publication, verify_publication
from grounded.merkle import create_inclusion_proof, verify_inclusion_proof
from grounded.policy_store import (
    PostgresPolicyStoreRoot,
    activate_publication, create_policy_store_anchor, export_policy_store, install_publication,
    inspect_policy_store, resolve_publication_at, restore_policy_store, verify_policy_store_anchor,
)
from grounded.policy_store_postgres import PostgresPolicyStoreError, PostgresPolicyStoreLockTimeout
from grounded.review_agreement import adjudicate_reviews, compare_reviews, verify_adjudication_artifact
from grounded.contracts import (
    ActiveGuardrailRequest, ActiveGuardrailResponse, ConversationTurn, GroundedVerificationRequest, GuardrailResponse,
    GroundedReplayResponse,
    validate_action_analysis_request, validate_action_analysis_response, validate_request,
)
from grounded.serialization import load_json, load_yaml
from grounded.runtime_health import runtime_health
from grounded.request_limits import RequestBodyLimitMiddleware, configured_max_request_bytes
from grounded.request_quota import RequestQuotaMiddleware, configured_request_quota
from grounded.request_idempotency import RequestIdempotencyMiddleware, configured_idempotency
from grounded.request_ids import RequestIDMiddleware
from grounded.response_security import NoStoreMiddleware
from grounded.request_auth import APIKeyAuthMiddleware
from grounded.telemetry import (
    configure_telemetry,
    end_request_span,
    record_batch_item_metrics,
    record_batch_job_metric,
    record_batch_lease_metric,
    record_http_metrics,
    start_request_span,
)
from grounded.telemetry import pipeline_stage
from grounded import batch_jobs, batch_webhooks
from grounded.guardrail import decide_delivery
from grounded.active_policy import (
    load_tenant_policy_keyring, replay_resolved_publication, verify_active_publication,
)
from pathlib import Path
from time import perf_counter


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report: dict[str, Any]
    request: dict[str, Any]


class ActivePolicyReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report: dict[str, Any]
    answer: str = Field(min_length=1, max_length=100_000)
    question: str = Field(default="", max_length=100_000)
    resolved_at: AwareDatetime
    publication_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    snapshot_id: str = Field(min_length=1, max_length=200)
    conversation: list[ConversationTurn] | None = None
    customer_context: dict[str, Any] | None = None
    use_tier_a_decomposer: bool | None = Field(default=None, strict=True)


class GroundingDiagnosticRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: str = Field(min_length=1, max_length=100_000)
    claim: str = Field(min_length=1, max_length=100_000)
    chunked: bool = Field(default=False, strict=True)


class ScalarDurationPredicate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variable: str = Field(min_length=1, max_length=200)
    value: int = Field(ge=0, le=1_000_000_000_000, strict=True)
    unit: Literal["calendar_day", "business_day"]
    comparator: Literal["<", "<=", ">", ">=", "=="] | None
    anchor: str | None = Field(min_length=1, max_length=200)


class RangeDurationPredicate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variable: str = Field(min_length=1, max_length=200)
    range: tuple[
        Annotated[StrictInt, Field(ge=0, le=1_000_000_000_000)],
        Annotated[StrictInt, Field(ge=0, le=1_000_000_000_000)],
    ] = Field(description="Ordered inclusive minimum and maximum whole-day values.")
    unit: Literal["calendar_day", "business_day"]
    comparator: Literal[None]
    anchor: str | None = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def range_is_ordered(self) -> "RangeDurationPredicate":
        if self.range[0] < 0 or self.range[1] > 1_000_000_000_000 or self.range[0] > self.range[1]:
            raise ValueError("range must contain two ordered nonnegative integers within the supported range.")
        return self


DurationPredicate = ScalarDurationPredicate | RangeDurationPredicate


class DurationComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim: DurationPredicate
    policy: DurationPredicate


class DurationCounterexample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int = Field(ge=0, le=1_000_000_000_001, strict=True)
    unit: Literal["calendar_day", "business_day"]
    anchor: str = Field(min_length=1, max_length=200)


class DurationComparisonResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    domain: Literal["nonnegative_whole_days"]
    binding_verified: Literal[False]
    claim: DurationPredicate
    policy: DurationPredicate
    status: Literal[
        "CONTAINED", "COUNTEREXAMPLE", "INCOMPARABLE", "INCOMPLETE",
        "INCONSISTENT_CLAIM", "INCONSISTENT_POLICY",
    ]
    counterexample: DurationCounterexample | None
    reason: str | None = None
    differences: list[Literal["variable", "unit", "anchor"]] | None = None


class SnapshotDiffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    before: dict[str, Any]
    after: dict[str, Any]
    before_rules: dict[str, Any] | None = None
    after_rules: dict[str, Any] | None = None
    impact_reviews: list[dict[str, Any]] | None = Field(default=None, max_length=1000)


class ImpactReviewStoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review: dict[str, Any]


class ImpactReviewStoreResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    snapshot_id: str
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    inserted: bool


class ImpactReviewListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    snapshot_id: str
    reviews: list[dict[str, Any]] = Field(max_length=1000)
    count: int = Field(ge=0, le=1000)
    coverage_verified: Literal[False]

    @model_validator(mode="after")
    def count_matches_reviews(self) -> "ImpactReviewListResponse":
        if self.count != len(self.reviews):
            raise ValueError("Impact review count must match the returned review list.")
        return self


class ImpactReviewDeleteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    cutoff: AwareDatetime
    deleted: int = Field(ge=0, le=10_000, strict=True)
    audit_recorded: bool = Field(strict=True)


class ImpactReviewHoldRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    reason: str = Field(min_length=1, max_length=500)


class ImpactReviewHoldReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


class ImpactReviewHoldReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    held: bool
    reason: str
    actor: str
    occurred_at: AwareDatetime
    changed: bool


class ImpactReviewHoldListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    holds: list[ImpactReviewHoldReceipt] = Field(max_length=1000)
    count: int = Field(ge=0, le=1000)


class ImpactReviewHoldAuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    action: Literal["placed", "released"]
    reason: str
    actor: str
    occurred_at: AwareDatetime


class ImpactReviewHoldAuditResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    events: list[ImpactReviewHoldAuditEvent] = Field(max_length=1000)
    count: int = Field(ge=0, le=1000)


class ImpactReviewRetentionAuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    snapshot_id: str = Field(min_length=1, max_length=200)
    recorded_at: AwareDatetime
    deleted_at: AwareDatetime


class ImpactReviewRetentionAuditResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    events: list[ImpactReviewRetentionAuditEvent] = Field(max_length=1000)
    count: int = Field(ge=0, le=1000)


class PublicationReadinessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    as_of: str | None = Field(default=None, max_length=10)
    require_source_coverage_review: bool = Field(default=False, strict=True)


class ApprovalMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    as_of: str | None = Field(default=None, max_length=10)
    require_source_coverage_review: bool = Field(default=False, strict=True)


class PolicyPublicationRequest(ApprovalMessageRequest):
    approvals: dict[str, Any]
    keyring: dict[str, Any]
    registry: dict[str, Any] | None = None
    candidate_suite: dict[str, Any] | None = None
    customer_context: dict[str, Any] | None = None

    @model_validator(mode="after")
    def reviewed_test_inputs_are_paired(self) -> "PolicyPublicationRequest":
        if (self.registry is None) != (self.candidate_suite is None):
            raise ValueError("registry and candidate_suite must be supplied together for the reviewed test gate.")
        if self.customer_context is not None and self.candidate_suite is None:
            raise ValueError("customer_context for policy tests requires registry and candidate_suite.")
        return self


class VerifyPublicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publication: dict[str, Any]
    keyring: dict[str, Any]


class PublicationProofRequest(VerifyPublicationRequest):
    kind: Literal["clause", "rule", "claim_binding"]
    item_id: str = Field(min_length=1, max_length=500)


class VerifyPublicationProofRequest(VerifyPublicationRequest):
    proof: dict[str, Any]


class PolicyStoreInstallRequest(VerifyPublicationRequest):
    pass


class PolicyStoreActivateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publication_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    keyring: dict[str, Any]


class PolicyStoreInspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyring: dict[str, Any]


class PolicyStoreBackupRequest(PolicyStoreInspectRequest):
    pass


class PolicyStoreAnchorRequest(PolicyStoreInspectRequest):
    anchor_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class PolicyStoreAnchorVerifyRequest(PolicyStoreInspectRequest):
    anchor: dict[str, Any]


class PolicyStoreAnchorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    anchor_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    event_count: int = Field(ge=1)
    event_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    publication_count: int = Field(ge=1)
    anchor_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class PolicyStoreAnchorVerificationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    valid: Literal[True]
    anchor_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    event_count: int = Field(ge=1)
    event_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    anchor_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class PolicyStoreRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backup: dict[str, Any]
    keyring: dict[str, Any]


class PolicyStoreResolveRequest(PolicyStoreInspectRequest):
    timestamp: str = Field(min_length=1, max_length=40)


class PolicyStoreClaimDiagnosticRequest(PolicyStoreResolveRequest):
    claim: dict[str, Any]
    registry: dict[str, Any]
    customer_context: dict[str, Any] | None = None


class PolicyStorePhraseDiagnosticRequest(PolicyStoreResolveRequest):
    answer: str = Field(min_length=1, max_length=100_000)
    customer_context: dict[str, Any] | None = None


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot: dict[str, Any]
    rules: dict[str, Any]
    clause_ids: list[str] = Field(default_factory=list, max_length=100)
    action: str | None = Field(default=None, max_length=500)
    max_depth: int = Field(default=2, ge=0, le=10)


class SnapshotReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    answer: str = Field(min_length=1, max_length=100_000)
    action: str | None = Field(default=None, max_length=500)
    index_path: str | None = Field(default=None, max_length=4096)
    include_models: bool = Field(default=False, strict=True)
    bindings: list[dict[str, Any]] | None = Field(default=None, max_length=8)
    customer_context: dict[str, Any] | None = None
    as_of: str | None = Field(default=None, max_length=10)


class EvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite: str = Field(min_length=1, max_length=2_000_000)
    gates: str | None = Field(default=None, max_length=100_000)


class APIIdentityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    tenant_id: str
    tenant_scoped: bool
    auth_mode: Literal["local", "shared_key", "tenant_key", "oidc"]
    key_id: str
    scopes: list[str]
    expires_at: str | None
    idempotency_enabled: bool


class ReviewAgreementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left: dict[str, Any]
    right: dict[str, Any]


class ReviewAdjudicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    left: dict[str, Any]
    right: dict[str, Any]
    adjudicator_id: str = Field(min_length=1, max_length=100)
    decisions: list[dict[str, Any]] = Field(max_length=100_000)
    answer_decisions: list[dict[str, Any]] = Field(default_factory=list, max_length=100_000)


class ReviewAdjudicationVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact: dict[str, Any]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot: dict[str, Any]
    index_path: str = Field(min_length=1, max_length=4096)
    query: str = Field(min_length=1, max_length=100_000)
    rules: dict[str, Any] | None = None
    action: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=50, ge=1, le=1000, strict=True)


class RetrievalEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    index_path: str = Field(min_length=1, max_length=4096)
    dataset: dict[str, Any]
    ks: list[Annotated[StrictInt, Field(ge=1, le=1000)]] = Field(default_factory=lambda: [5, 10, 20], min_length=1, max_length=20)

    @model_validator(mode="after")
    def cutoffs_are_unique(self) -> "RetrievalEvaluationRequest":
        if len(set(self.ks)) != len(self.ks):
            raise ValueError("Retrieval evaluation cutoffs must be unique.")
        return self


class ActionAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    subject: str = Field(min_length=1, max_length=500)
    action: str = Field(min_length=1, max_length=500)
    object: str = Field(min_length=1, max_length=500)
    customer_context: dict[str, Any] | None = None
    as_of: str | None = Field(default=None, max_length=10)
    assumptions: list[dict[str, Any]] = Field(default_factory=list)
    favorable_open_exceptions: bool = Field(default=False, strict=True)
    required_exception_ids: list[str] | None = Field(default=None, max_length=1000)
    assume_exceptions_absent: list[str] | None = Field(default=None, max_length=1000)
    assumption_alternatives: list[list[dict[str, Any]]] | None = Field(default=None, max_length=100)


class ClaimDiagnosticRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    claim: dict[str, Any]
    registry: dict[str, Any]
    customer_context: dict[str, Any] | None = None
    as_of: str | None = Field(default=None, max_length=10)


class PolicyTestGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    registry: dict[str, Any]
    customer_context: dict[str, Any] | None = None
    as_of: str | None = Field(default=None, max_length=10)


class ReviewedPolicyTestRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    registry: dict[str, Any]
    candidate_suite: dict[str, Any]
    customer_context: dict[str, Any] | None = None
    as_of: str | None = Field(default=None, max_length=10)


class PolicyClauseSpanEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: dict[str, Any]
    rules: dict[str, Any]
    clause_id: str = Field(min_length=1, max_length=4096)
    start: StrictInt
    end: StrictInt


class StrictJSONRoute(APIRoute):
    """Reject ambiguous JSON before FastAPI's typed request decoding."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def strict_handler(request: Request) -> Response:
            started_at = perf_counter()
            span, token = start_request_span(
                getattr(request.app.state, "grounded_tracer", None),
                request.method,
                self.path,
                getattr(request.state, "request_id", None),
                request.headers.get("traceparent"),
            )
            status_code: int | None = None
            try:
                is_multipart = request.headers.get("content-type", "").lower().startswith("multipart/form-data")
                if not is_multipart:
                    body = await request.body()
                else:
                    body = b""
                if body:
                    try:
                        load_json(body)
                    except (UnicodeError, ValueError) as error:
                        raise HTTPException(status_code=422, detail="Invalid JSON request body.") from error
                response = await original_handler(request)
                status_code = response.status_code
                return response
            except HTTPException as error:
                status_code = error.status_code
                raise
            except Exception:
                status_code = 500
                raise
            finally:
                end_request_span(span, token, status_code)
                record_http_metrics(
                    getattr(request.app.state, "grounded_request_counter", None),
                    getattr(request.app.state, "grounded_request_duration", None),
                    request.method,
                    self.path,
                    status_code,
                    perf_counter() - started_at,
                )

        return strict_handler


app = FastAPI(title="Grounded local development API", version="0.1.0")
logger = logging.getLogger("grounded.api")


@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(_request: Request, _error: RequestValidationError) -> JSONResponse:
    """Avoid echoing customer-provided values in FastAPI's default 422 response."""
    return JSONResponse(
        status_code=422,
        content={"detail": [{
            "loc": ["request"],
            "msg": "Request validation failed. Submitted values are omitted for privacy; check the API schema.",
            "type": "request_validation_error",
        }]},
    )


_BATCH_TASKS: set[asyncio.Task[None]] = set()
_BATCH_WORKER = asyncio.Semaphore(1)
_BATCH_WORKER_ID = uuid4().hex
_BATCH_RETENTION_TASK: asyncio.Task[None] | None = None
_BATCH_WEBHOOK_TASK: asyncio.Task[None] | None = None
_BATCH_RECOVERY_TASK: asyncio.Task[None] | None = None
_BATCH_WEBHOOK_TARGETS: dict[str, batch_webhooks.WebhookTarget] = {}
_IDEMPOTENCY_CONFIG = configured_idempotency()
app.add_middleware(RequestIdempotencyMiddleware, config=_IDEMPOTENCY_CONFIG)
app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=configured_max_request_bytes())
app.add_middleware(RequestQuotaMiddleware, config=configured_request_quota())
app.add_middleware(APIKeyAuthMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(NoStoreMiddleware)
app.router.route_class = StrictJSONRoute
configure_telemetry(app)
grounding_service = LocalGroundingService(os.environ.get("GROUNDED_FACTCG_MODEL_DIR"))
nli_service = LocalNliService(os.environ.get("GROUNDED_NLI_MODEL_DIR"))


def _batch_tenant_id(request: Request) -> str:
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant_id):
        raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing or invalid.")
    return tenant_id


def _schedule_batch(batch_id: str, tenant_id: str) -> None:
    if _batch_worker_mode() == "external":
        return
    if any(task.get_name() == batch_id for task in _BATCH_TASKS):
        return
    task = asyncio.create_task(_run_verification_batch(batch_id, tenant_id), name=batch_id)
    _BATCH_TASKS.add(task)
    task.add_done_callback(_batch_task_finished)


def _batch_task_finished(task: asyncio.Task[None]) -> None:
    _BATCH_TASKS.discard(task)
    if not task.cancelled():
        error = task.exception()
        if error is not None:
            logger.error("Durable verification batch worker failed (%s).", type(error).__name__)


def _reschedule_batch_after_turn(
    task: asyncio.Task[None], batch_id: str, tenant_id: str,
) -> None:
    """Put a batch with remaining items behind other locally queued batches."""
    if not task.cancelled():
        _schedule_batch(batch_id, tenant_id)


def _verify_batch_item(request_json: str) -> dict[str, Any]:
    request = _validated_request(GroundedVerificationRequest.model_validate_json(request_json))
    return _run_request_verification(request)


async def _renew_batch_lease(batch_id: str, tenant_id: str, worker_id: str) -> None:
    interval = max(5, batch_jobs.worker_lease_seconds() // 3)
    while True:
        await asyncio.sleep(interval)
        try:
            if not await asyncio.to_thread(batch_jobs.heartbeat_batch, batch_id, tenant_id, worker_id):
                record_batch_lease_metric(getattr(app.state, "grounded_batch_lease_counter", None), "lost")
                return
            record_batch_lease_metric(getattr(app.state, "grounded_batch_lease_counter", None), "renewed")
        except batch_jobs.BatchStoreError as error:
            record_batch_lease_metric(getattr(app.state, "grounded_batch_lease_counter", None), "error")
            logger.error("Durable batch worker lease failed (%s).", type(error).__name__)


def _batch_worker_mode() -> str:
    mode = os.environ.get("GROUNDED_BATCH_WORKER_MODE", "inline").strip().lower()
    if mode not in {"inline", "external"}:
        raise RuntimeError("GROUNDED_BATCH_WORKER_MODE must be inline or external.")
    return mode


async def _run_verification_batch(
    batch_id: str,
    tenant_id: str,
    *,
    worker_id: str | None = None,
    already_claimed: bool = False,
) -> None:
    owner = worker_id or _BATCH_WORKER_ID
    async with _BATCH_WORKER:
        lease_task: asyncio.Task[None] | None = None
        try:
            started = already_claimed or await asyncio.to_thread(
                batch_jobs.start_batch, batch_id, tenant_id, worker_id=owner,
            )
            if not started:
                return
            lease_task = asyncio.create_task(_renew_batch_lease(batch_id, tenant_id, owner))
            cancelled = await asyncio.to_thread(batch_jobs.batch_cancel_requested, batch_id, tenant_id)
            if cancelled:
                status = await asyncio.to_thread(batch_jobs.finish_batch, batch_id, tenant_id, worker_id=owner)
                record_batch_job_metric(getattr(app.state, "grounded_batch_job_counter", None), status)
                return
            item = await asyncio.to_thread(batch_jobs.claim_next_item, batch_id, tenant_id, worker_id=owner)
            if item is not None:
                ordinal, request_json = item
                item_started = perf_counter()
                outcome = "processed"
                try:
                    report = await asyncio.to_thread(_verify_batch_item, request_json)
                    result_json = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
                    await asyncio.to_thread(
                        batch_jobs.record_item_result, batch_id, tenant_id, ordinal,
                        result_json=result_json, error_code=None, worker_id=owner,
                    )
                except HTTPException as error:
                    outcome = "rejected"
                    await asyncio.to_thread(
                        batch_jobs.record_item_result, batch_id, tenant_id, ordinal,
                        result_json=None, error_code=f"request_rejected_{error.status_code}", worker_id=owner,
                    )
                except Exception:
                    outcome = "failed"
                    logger.warning("Verification failed for one durable batch item.")
                    await asyncio.to_thread(
                        batch_jobs.record_item_result, batch_id, tenant_id, ordinal,
                        result_json=None, error_code="verification_failed", worker_id=owner,
                    )
                finally:
                    record_batch_item_metrics(
                        getattr(app.state, "grounded_batch_item_counter", None),
                        getattr(app.state, "grounded_batch_item_duration", None),
                        outcome,
                        perf_counter() - item_started,
                    )
            status = await asyncio.to_thread(batch_jobs.finish_batch, batch_id, tenant_id, worker_id=owner)
            if status in {"succeeded", "completed_with_errors", "cancelled"}:
                record_batch_job_metric(getattr(app.state, "grounded_batch_job_counter", None), status)
            if status == "queued":
                task = asyncio.current_task()
                if task is not None:
                    task.add_done_callback(
                        lambda finished: _reschedule_batch_after_turn(finished, batch_id, tenant_id),
                    )
        except asyncio.CancelledError:
            raise
        except batch_jobs.BatchStoreError as error:
            logger.error("Durable verification batch storage failed (%s).", type(error).__name__)
        finally:
            if lease_task is not None:
                lease_task.cancel()
                await asyncio.gather(lease_task, return_exceptions=True)


async def _recover_verification_batches() -> None:
    global _BATCH_RECOVERY_TASK, _BATCH_RETENTION_TASK, _BATCH_WEBHOOK_TASK, _BATCH_WEBHOOK_TARGETS
    _BATCH_WEBHOOK_TARGETS = await asyncio.to_thread(batch_webhooks.load_targets)
    batch_jobs.set_webhook_tenants(set(_BATCH_WEBHOOK_TARGETS))
    batch_store_configured = any(
        os.environ.get(name, "").strip()
        for name in ("GROUNDED_BATCH_DATABASE_URL", "GROUNDED_BATCH_STORE_DIR")
    )
    if _BATCH_WEBHOOK_TARGETS and not batch_store_configured:
        raise RuntimeError("Batch webhook delivery requires durable batch storage.")
    try:
        pending = await asyncio.to_thread(batch_jobs.recover_pending_batches)
    except batch_jobs.BatchStoreError:
        # Batch storage is optional; an unset store leaves the rest of the API available.
        if batch_store_configured or _BATCH_WEBHOOK_TARGETS:
            raise
        return
    if _batch_worker_mode() == "external":
        return
    if _BATCH_WEBHOOK_TARGETS and (_BATCH_WEBHOOK_TASK is None or _BATCH_WEBHOOK_TASK.done()):
        _BATCH_WEBHOOK_TASK = asyncio.create_task(_batch_webhook_loop(), name="grounded-batch-webhooks")
    for batch_id, tenant_id in pending:
        _schedule_batch(batch_id, tenant_id)
    if _BATCH_RETENTION_TASK is None or _BATCH_RETENTION_TASK.done():
        _BATCH_RETENTION_TASK = asyncio.create_task(_batch_retention_loop(), name="grounded-batch-retention")
    if _BATCH_RECOVERY_TASK is None or _BATCH_RECOVERY_TASK.done():
        _BATCH_RECOVERY_TASK = asyncio.create_task(_batch_recovery_loop(), name="grounded-batch-recovery")


async def _batch_webhook_loop() -> None:
    while True:
        try:
            event = await asyncio.to_thread(batch_jobs.claim_webhook_event)
        except batch_jobs.BatchStoreError:
            logger.warning("Batch webhook outbox could not be read.")
            await asyncio.sleep(5)
            continue
        if event is None:
            await asyncio.sleep(1)
            continue
        target = _BATCH_WEBHOOK_TARGETS.get(str(event["tenant_id"]))
        payload = str(event["payload_json"]).encode("utf-8")
        error_code: str | None = None
        if target is None:
            error_code = "configuration_missing"
        else:
            error_code = await asyncio.to_thread(
                batch_webhooks.deliver, payload, target, str(event["event_id"]), str(event["event_type"]),
            )
        try:
            await asyncio.to_thread(batch_jobs.finish_webhook_event, str(event["event_id"]), error_code=error_code)
        except batch_jobs.BatchStoreError:
            logger.warning("Batch webhook delivery state could not be saved.")


async def _batch_retention_loop() -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            await asyncio.to_thread(batch_jobs.purge_expired_batches)
        except batch_jobs.BatchStoreError:
            logger.warning("Durable batch retention cleanup failed.")


async def _batch_recovery_loop() -> None:
    while True:
        await asyncio.sleep(15)
        try:
            pending = await asyncio.to_thread(batch_jobs.recover_pending_batches)
            for batch_id, tenant_id in pending:
                _schedule_batch(batch_id, tenant_id)
        except batch_jobs.BatchStoreError as error:
            logger.warning("Durable batch lease recovery failed (%s).", type(error).__name__)


async def _stop_verification_batches() -> None:
    tasks_list = list(_BATCH_TASKS)
    if _BATCH_RETENTION_TASK is not None:
        tasks_list.append(_BATCH_RETENTION_TASK)
    if _BATCH_WEBHOOK_TASK is not None:
        tasks_list.append(_BATCH_WEBHOOK_TASK)
    if _BATCH_RECOVERY_TASK is not None:
        tasks_list.append(_BATCH_RECOVERY_TASK)
    tasks = tuple(tasks_list)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


app.router.on_startup.append(_recover_verification_batches)
app.router.on_shutdown.append(_stop_verification_batches)


@app.get("/health/live")
def health_live() -> dict[str, str]:
    """Report that the API process can answer requests."""
    return {"status": "alive", "service": "grounded-local-api"}


@app.get("/health/ready")
def health_ready() -> JSONResponse:
    """Report core contract readiness and explicitly disclose verifier limits."""
    result = runtime_health()
    if result["status"] != "ready":
        return JSONResponse(status_code=503, content=result)
    return JSONResponse(status_code=200, content=result)


@app.get("/v1/auth/identity", response_model=APIIdentityResponse)
def auth_identity(request: Request) -> dict[str, Any]:
    """Expose the authenticated scope to the dashboard without accepting caller-supplied identity headers."""
    return {
        "schema_version": "0.1",
        "tenant_id": getattr(request.state, "tenant_id", "local"),
        "tenant_scoped": getattr(request.state, "tenant_scoped", False),
        "auth_mode": getattr(request.state, "auth_mode", "local"),
        "key_id": getattr(request.state, "api_key_id", "local"),
        "scopes": getattr(request.state, "api_scopes", ["api:admin"]),
        "expires_at": getattr(request.state, "api_key_expires_at", None),
        "idempotency_enabled": _IDEMPOTENCY_CONFIG is not None,
    }


def _policy_store_root(request: Request) -> Path | PostgresPolicyStoreRoot:
    if os.environ.get("GROUNDED_POLICY_STORE_DATABASE_URL", "").strip():
        if not getattr(request.state, "tenant_scoped", False):
            raise HTTPException(status_code=403, detail="PostgreSQL policy history requires tenant-scoped authentication.")
        tenant_id = getattr(request.state, "tenant_id", None)
        if not isinstance(tenant_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant_id):
            raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing or invalid.")
        return PostgresPolicyStoreRoot(tenant_id)
    configured = os.environ.get("GROUNDED_POLICY_STORE_DIR")
    if not configured:
        raise HTTPException(status_code=503, detail="Set GROUNDED_POLICY_STORE_DIR to enable local policy history.")
    root = Path(configured).expanduser()
    if not root.is_absolute():
        raise HTTPException(status_code=503, detail="GROUNDED_POLICY_STORE_DIR must be an absolute path.")
    if getattr(request.state, "tenant_scoped", False):
        tenant_id = getattr(request.state, "tenant_id", None)
        if not isinstance(tenant_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant_id):
            raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing or invalid.")
        try:
            base_root = root.resolve()
            tenant_root = root / tenant_id
            tenant_root.mkdir(parents=True, exist_ok=True)
            if tenant_root.is_symlink():
                raise HTTPException(status_code=403, detail="Tenant policy directory must not be a symbolic link.")
            root = tenant_root.resolve(strict=True)
        except OSError as error:
            raise HTTPException(status_code=503, detail="Unable to prepare tenant policy storage.") from error
        if not root.is_relative_to(base_root):
            raise HTTPException(status_code=403, detail="Tenant policy directory is outside the configured store.")
    return root


def _policy_store_restore_root(request: Request) -> tuple[Path, Path]:
    configured = os.environ.get("GROUNDED_POLICY_STORE_RESTORE_DIR")
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="Set GROUNDED_POLICY_STORE_RESTORE_DIR to a separate path that does not yet exist to enable staged restore.",
        )
    restore_base = Path(configured).expanduser()
    if not restore_base.is_absolute():
        raise HTTPException(status_code=503, detail="GROUNDED_POLICY_STORE_RESTORE_DIR must be an absolute path.")
    if restore_base.is_symlink():
        raise HTTPException(status_code=503, detail="GROUNDED_POLICY_STORE_RESTORE_DIR must not be a symbolic link.")
    active_root_value = _policy_store_root(request)
    if not isinstance(active_root_value, Path):
        raise HTTPException(status_code=409, detail="PostgreSQL restores do not use a filesystem recovery directory.")
    active_root = active_root_value.resolve(strict=False)
    tenant_scoped = getattr(request.state, "tenant_scoped", False)
    tenant_id = getattr(request.state, "tenant_id", None)
    if tenant_scoped and (not isinstance(tenant_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant_id)):
        raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing or invalid.")
    target = restore_base / tenant_id if tenant_scoped and isinstance(tenant_id, str) else restore_base
    target_resolved = target.resolve(strict=False)
    if active_root == target_resolved or active_root.is_relative_to(target_resolved) or target_resolved.is_relative_to(active_root):
        raise HTTPException(status_code=503, detail="The restore directory must be separate from the active policy store.")
    return restore_base, target


def _tenant_index_path(request: Request, index_path: str) -> Path:
    """Constrain filesystem-backed retrieval to the authenticated tenant directory."""
    path = Path(index_path).expanduser()
    if not getattr(request.state, "tenant_scoped", False):
        return path
    configured = os.environ.get("GROUNDED_TENANT_DATA_DIR")
    if not configured:
        raise HTTPException(status_code=503, detail="Set GROUNDED_TENANT_DATA_DIR for tenant-scoped index access.")
    base = Path(configured).expanduser()
    if not base.is_absolute():
        raise HTTPException(status_code=503, detail="GROUNDED_TENANT_DATA_DIR must be an absolute path.")
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant_id):
        raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing or invalid.")
    try:
        resolved_base = base.resolve(strict=True)
        tenant_path = resolved_base / tenant_id
        if tenant_path.is_symlink():
            raise HTTPException(status_code=403, detail="Tenant data directory must not be a symbolic link.")
        tenant_root = tenant_path.resolve(strict=True)
        candidate = path if path.is_absolute() else tenant_root / path
        resolved = candidate.resolve(strict=True)
    except OSError as error:
        raise HTTPException(status_code=404, detail="Tenant index path was not found.") from error
    if not tenant_root.is_relative_to(resolved_base):
        raise HTTPException(status_code=403, detail="Tenant data directory is outside the configured root.")
    if not resolved.is_relative_to(tenant_root):
        raise HTTPException(status_code=403, detail="Index path is outside the authenticated tenant data directory.")
    return resolved


def _impact_review_store_path(request: Request) -> Path:
    """Resolve a separate impact-review database inside the authenticated tenant root."""
    configured = os.environ.get("GROUNDED_IMPACT_REVIEW_STORE_DIR")
    if not configured:
        raise HTTPException(status_code=503, detail="Set GROUNDED_IMPACT_REVIEW_STORE_DIR to enable impact review storage.")
    base = Path(configured).expanduser()
    if not base.is_absolute():
        raise HTTPException(status_code=503, detail="GROUNDED_IMPACT_REVIEW_STORE_DIR must be an absolute path.")
    if base.is_symlink():
        raise HTTPException(status_code=503, detail="GROUNDED_IMPACT_REVIEW_STORE_DIR must not be a symbolic link.")
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        resolved_base = base.resolve(strict=True)
        if not resolved_base.is_dir():
            raise HTTPException(status_code=503, detail="Impact review storage root must be a directory.")
        if os.name == "posix" and stat.S_IMODE(resolved_base.stat().st_mode) & 0o077:
            raise HTTPException(status_code=503, detail="Impact review storage root must not be accessible by group or other users.")
        if getattr(request.state, "tenant_scoped", False):
            tenant_id = getattr(request.state, "tenant_id", None)
            if not isinstance(tenant_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tenant_id):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing or invalid.")
            tenant_root = resolved_base / tenant_id
            if tenant_root.is_symlink():
                raise HTTPException(status_code=403, detail="Tenant impact review directory must not be a symbolic link.")
            tenant_root.mkdir(mode=0o700, exist_ok=True)
            resolved_tenant_root = tenant_root.resolve(strict=True)
            if not resolved_tenant_root.is_relative_to(resolved_base):
                raise HTTPException(status_code=403, detail="Tenant impact review directory is outside the configured store.")
            if os.name == "posix" and stat.S_IMODE(resolved_tenant_root.stat().st_mode) & 0o077:
                raise HTTPException(status_code=503, detail="Tenant impact review directory must not be accessible by group or other users.")
        else:
            resolved_tenant_root = resolved_base
        database = resolved_tenant_root / "impact-reviews.sqlite3"
        if database.is_symlink():
            raise HTTPException(status_code=403, detail="Impact review database must not be a symbolic link.")
        return database
    except HTTPException:
        raise
    except OSError as error:
        raise HTTPException(status_code=503, detail="Unable to prepare impact review storage.") from error


def _configured_embedding_model_dir() -> Path | None:
    """Read an operator-configured local model; API callers cannot select filesystem paths."""
    configured = os.environ.get("GROUNDED_EMBEDDING_MODEL_DIR")
    if not configured:
        return None
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=503, detail="GROUNDED_EMBEDDING_MODEL_DIR must be an absolute path.")
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise HTTPException(status_code=503, detail="Configured embedding model directory is unavailable.") from error
    if not resolved.is_dir():
        raise HTTPException(status_code=503, detail="Configured embedding model path must be a directory.")
    return resolved


def _configured_reranker_model_dir() -> Path | None:
    """Read an operator-configured local reranker; API callers cannot select filesystem paths."""
    configured = os.environ.get("GROUNDED_RERANKER_MODEL_DIR")
    if not configured:
        return None
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise HTTPException(status_code=503, detail="GROUNDED_RERANKER_MODEL_DIR must be an absolute path.")
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise HTTPException(status_code=503, detail="Configured reranker model directory is unavailable.") from error
    if not resolved.is_dir():
        raise HTTPException(status_code=503, detail="Configured reranker model path must be a directory.")
    return resolved


@app.post("/v1/verify")
def verify_answer(request: GroundedVerificationRequest) -> dict[str, Any]:
    request = _validated_request(request)
    try:
        return _run_request_verification(request)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/v1/guardrail", response_model=GuardrailResponse)
def guardrail_answer(request: GroundedVerificationRequest) -> dict[str, Any]:
    """Return a buffered report and conservative provisional delivery action."""
    if request.mode != "inline":
        raise HTTPException(status_code=422, detail="The guardrail endpoint requires mode='inline'.")
    request = _validated_request(request, allow_inline=True)
    try:
        report = _run_request_verification(request)
        return {"schema_version": "0.1", "report": report,
                "delivery": decide_delivery(report)}
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/v1/guardrail/active", response_model=ActiveGuardrailResponse, response_model_exclude_unset=True)
def guardrail_active_policy(request: ActiveGuardrailRequest, http_request: Request) -> dict[str, Any]:
    """Verify with the authenticated tenant's currently active signed policy."""
    if not getattr(http_request.state, "tenant_scoped", False):
        raise HTTPException(status_code=403, detail="Active-policy guardrail requires tenant-scoped authentication.")
    tenant_id = getattr(http_request.state, "tenant_id", None)
    configured = os.environ.get("GROUNDED_POLICY_KEYRINGS_DIR", "").strip()
    if not configured:
        raise HTTPException(status_code=503, detail="Trusted tenant policy keyrings are not configured.")
    keyring_root = Path(configured).expanduser()
    try:
        if not isinstance(tenant_id, str):
            raise ValueError("Authenticated tenant identity is missing.")
        keyring = load_tenant_policy_keyring(keyring_root, tenant_id)
        active = verify_active_publication(
            _policy_store_root(http_request), keyring, request.answer, request.question,
            customer_context=request.customer_context,
            conversation=[turn.model_dump() for turn in request.conversation] if request.conversation else None,
            use_tier_a=(request.use_tier_a_decomposer if request.use_tier_a_decomposer is not None
                        else os.environ.get("GROUNDED_TIER_A_DECOMPOSER") == "1"),
            resolved_at=(request.resolved_at.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
                         if request.resolved_at is not None else None),
        )
        report = active.pop("report")
        return {**active, "tenant_id": tenant_id, "report": report,
                "delivery": decide_delivery(report)}
    except HTTPException:
        raise
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        logger.warning("Active tenant policy guardrail could not resolve a verified publication (%s).", type(error).__name__)
        raise HTTPException(status_code=503, detail="A verified active tenant policy is unavailable.") from error


@app.post("/v1/replay/active", response_model=GroundedReplayResponse, response_model_exclude_unset=True)
def replay_active_policy(request: ActivePolicyReplayRequest, http_request: Request) -> dict[str, Any]:
    """Replay against the authenticated tenant's signed publication active at the recorded time."""
    if not getattr(http_request.state, "tenant_scoped", False):
        raise HTTPException(status_code=403, detail="Active-policy replay requires tenant-scoped authentication.")
    tenant_id = getattr(http_request.state, "tenant_id", None)
    configured = os.environ.get("GROUNDED_POLICY_KEYRINGS_DIR", "").strip()
    if not configured:
        raise HTTPException(status_code=503, detail="Trusted tenant policy keyrings are not configured.")
    try:
        if not isinstance(tenant_id, str):
            raise ValueError("Authenticated tenant identity is missing.")
        keyring = load_tenant_policy_keyring(Path(configured).expanduser(), tenant_id)
        timestamp = request.resolved_at.isoformat(timespec="microseconds").replace("+00:00", "Z")
        resolved = resolve_publication_at(_policy_store_root(http_request), timestamp, keyring)
        publication = resolved.get("publication")
        if not isinstance(publication, dict):
            raise ValueError("The historical policy store returned an invalid publication.")
        snapshot = publication.get("snapshot")
        if not isinstance(snapshot, dict):
            raise ValueError("The historical signed publication has no valid snapshot.")
        if (publication.get("publication_hash") != request.publication_hash
                or snapshot.get("snapshot_id") != request.snapshot_id):
            raise ValueError("The requested signed publication identity does not match the historical policy store.")
        return replay_resolved_publication(
            request.report, resolved, request.answer, request.question,
            customer_context=request.customer_context,
            conversation=[turn.model_dump() for turn in request.conversation] if request.conversation else None,
            use_tier_a=request.use_tier_a_decomposer,
        )
    except HTTPException:
        raise
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.") from error
    except OSError as error:
        raise HTTPException(status_code=503, detail="The historical policy store is temporarily unavailable.") from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (OSError, KeyError, TypeError) as error:
        logger.warning("Active tenant policy replay failed (%s).", type(error).__name__)
        raise HTTPException(status_code=503, detail="The historical signed tenant policy is unavailable.") from error


_MAX_BATCH_UPLOAD_BYTES = 8 * 1024 * 1024
_MAX_BATCH_ITEMS = 500
_MAX_POLICY_UPLOAD_FILE_BYTES = 64 * 1024 * 1024
_MAX_POLICY_UPLOAD_TOTAL_BYTES = 512 * 1024 * 1024
_MAX_POLICY_UPLOAD_FILES = 500
_MAX_POLICY_UPLOAD_METADATA_BYTES = 2 * 1024 * 1024
_POLICY_UPLOAD_SUFFIXES = {".txt", ".pdf", ".docx", ".html", ".htm"}


async def _close_policy_uploads(files: list[UploadFile]) -> None:
    for upload in files:
        await upload.close()


@app.post("/v1/policy/compile")
async def compile_uploaded_policy(
    files: list[UploadFile] = File(...),
    pdf_parser: str = Form(default="pypdf"),
    pdf_ocr_language: str = Form(default="iso:en", max_length=64),
    pdf_fallback: str = Form(default="none"),
    metadata_json: str | None = Form(default=None, max_length=_MAX_POLICY_UPLOAD_METADATA_BYTES),
) -> dict[str, Any]:
    """Compile uploaded policy documents into a temporary, unapproved draft."""
    if not files or len(files) > _MAX_POLICY_UPLOAD_FILES:
        await _close_policy_uploads(files)
        raise HTTPException(status_code=413, detail="Upload between one and 500 policy documents.")
    if pdf_parser not in {"pypdf", "docling"} or pdf_fallback not in {"none", "granite_docling"}:
        await _close_policy_uploads(files)
        raise HTTPException(status_code=422, detail="Select a supported local PDF parser and fallback.")
    if pdf_fallback != "none" and pdf_parser != "docling":
        await _close_policy_uploads(files)
        raise HTTPException(status_code=422, detail="Granite-Docling fallback requires the Docling PDF parser.")
    if not re.fullmatch(r"iso:[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", pdf_ocr_language):
        await _close_policy_uploads(files)
        raise HTTPException(status_code=422, detail="PDF OCR language must be a BCP-47 tag prefixed with iso:, such as iso:en.")
    request_limit = configured_max_request_bytes()
    upload_limit = min(_MAX_POLICY_UPLOAD_TOTAL_BYTES, request_limit - 1_048_576)
    if upload_limit <= 0:
        await _close_policy_uploads(files)
        raise HTTPException(status_code=413, detail="The configured request limit leaves no room for a policy upload.")

    metadata: dict[str, Any] | None = None
    if metadata_json is not None:
        if len(metadata_json.encode("utf-8")) > _MAX_POLICY_UPLOAD_METADATA_BYTES:
            await _close_policy_uploads(files)
            raise HTTPException(status_code=413, detail="Policy metadata exceeds the 2 MiB limit.")
        try:
            parsed_metadata = load_json(metadata_json)
        except (UnicodeError, ValueError) as error:
            await _close_policy_uploads(files)
            raise HTTPException(status_code=422, detail="Policy metadata must be valid strict JSON.") from error
        if not isinstance(parsed_metadata, dict):
            await _close_policy_uploads(files)
            raise HTTPException(status_code=422, detail="Policy metadata root must be a JSON object.")
        metadata = parsed_metadata

    try:
        with tempfile.TemporaryDirectory(prefix="grounded-dashboard-policy-") as staging:
            directory = Path(staging)
            documents = directory / "documents"
            documents.mkdir()
            source_objects: list[dict[str, Any]] = []
            total_bytes = 0
            for index, upload in enumerate(files, start=1):
                raw_name = (upload.filename or "").replace("\\", "/").rsplit("/", maxsplit=1)[-1]
                suffix = Path(raw_name).suffix.lower()
                if not raw_name or suffix not in _POLICY_UPLOAD_SUFFIXES:
                    raise HTTPException(
                        status_code=415,
                        detail="Upload .txt, .pdf, .docx, .html, or .htm policy files.",
                    )
                target = documents / f"{index:04d}{suffix}"
                digest = hashlib.sha256()
                file_bytes = 0
                try:
                    with target.open("xb") as output:
                        while chunk := await upload.read(1024 * 1024):
                            file_bytes += len(chunk)
                            total_bytes += len(chunk)
                            if file_bytes > _MAX_POLICY_UPLOAD_FILE_BYTES:
                                raise HTTPException(
                                    status_code=413, detail="A policy document exceeds the 64 MiB per-file limit.",
                                )
                            if total_bytes > upload_limit:
                                raise HTTPException(
                                    status_code=413,
                                    detail=f"Policy uploads exceed the effective {upload_limit}-byte limit "
                                           "set by the API request ceiling.",
                                )
                            digest.update(chunk)
                            output.write(chunk)
                finally:
                    await upload.close()
                source_objects.append({
                    "document_id": f"documents/{index:04d}{suffix}",
                    "original_name": raw_name[:256],
                    "source_sha256": digest.hexdigest(),
                    "size_bytes": file_bytes,
                })
            source_connector = {"type": "dashboard_upload", "objects": source_objects}
            snapshot = await asyncio.to_thread(
                compile_text_policies, directory, include_pdf=True, metadata=metadata,
                pdf_parser=pdf_parser, pdf_fallback=pdf_fallback, source_connector=source_connector,
                pdf_ocr_language=pdf_ocr_language,
            )
    except (ImportError, OSError, UnicodeError, ValueError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    finally:
        for upload in files:
            await upload.close()
    return {"snapshot": snapshot, "rules": None, "draft_only": True}


@app.post("/v1/batches", status_code=202)
async def create_verification_batch(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    """Queue a bounded JSON Lines file for tenant-scoped verification."""
    tenant_id = _batch_tenant_id(request)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".jsonl", ".ndjson"}:
        await file.close()
        raise HTTPException(status_code=415, detail="Upload a .jsonl or .ndjson verification file.")
    try:
        payload = await file.read(_MAX_BATCH_UPLOAD_BYTES + 1)
    finally:
        await file.close()
    if len(payload) > _MAX_BATCH_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The JSON Lines file exceeds the 8 MiB batch limit.")
    requests: list[str] = []
    for line_number, line in enumerate(payload.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = GroundedVerificationRequest.model_validate(load_json(line))
            validated = _validated_request(item)
        except HTTPException as error:
            raise HTTPException(
                status_code=error.status_code,
                detail=f"Verification request on JSON Lines line {line_number} is not supported.",
            ) from error
        except (UnicodeError, ValueError, TypeError):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid verification request on JSON Lines line {line_number}.",
            ) from None
        requests.append(validated.model_dump_json())
        if len(requests) > _MAX_BATCH_ITEMS:
            raise HTTPException(status_code=413, detail="A verification batch may contain at most 500 items.")
    if not requests:
        raise HTTPException(status_code=422, detail="The JSON Lines file contains no verification requests.")
    idempotency_key = request.headers.get("idempotency-key")
    key_hash = hashlib.sha256(idempotency_key.encode("ascii")).hexdigest() if idempotency_key else None
    payload_hash = hashlib.sha256(
        json.dumps(requests, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest() if key_hash else None
    try:
        batch_id = await asyncio.to_thread(
            batch_jobs.create_batch,
            tenant_id,
            requests,
            idempotency_key_hash=key_hash,
            request_hash=payload_hash,
        )
        _schedule_batch(batch_id, tenant_id)
        result = await asyncio.to_thread(batch_jobs.get_batch, batch_id, tenant_id)
    except batch_jobs.BatchIdempotencyConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except batch_jobs.BatchQueueFull as error:
        raise HTTPException(status_code=429, detail=str(error), headers={"Retry-After": "5"}) from error
    except batch_jobs.BatchStoreError as error:
        raise HTTPException(status_code=503, detail=str(error), headers={"Retry-After": "1"}) from error
    return result or {"batch_id": batch_id, "status": "queued", "total": len(requests)}


@app.get("/v1/batches")
def list_verification_batches(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> dict[str, Any]:
    try:
        return {"items": batch_jobs.list_batches(_batch_tenant_id(request), limit=limit, offset=offset)}
    except batch_jobs.BatchStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/v1/batches/{batch_id}")
def get_verification_batch(batch_id: str, request: Request) -> dict[str, Any]:
    try:
        result = batch_jobs.get_batch(batch_id, _batch_tenant_id(request))
    except ValueError:
        result = None
    except batch_jobs.BatchStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if result is None:
        raise HTTPException(status_code=404, detail="Verification batch not found.")
    return result


@app.get("/v1/batches/{batch_id}/items")
def get_verification_batch_items(
    batch_id: str,
    request: Request,
    limit: int = Query(default=10, ge=1, le=10),
    offset: int = Query(default=0, ge=0, le=500),
) -> dict[str, Any]:
    try:
        result = batch_jobs.batch_items(batch_id, _batch_tenant_id(request), limit=limit, offset=offset)
    except ValueError:
        result = None
    except batch_jobs.BatchStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if result is None:
        raise HTTPException(status_code=404, detail="Verification batch not found.")
    return {"items": result, "offset": offset, "limit": limit}


@app.post("/v1/batches/{batch_id}/cancel")
def cancel_verification_batch(batch_id: str, request: Request) -> dict[str, Any]:
    try:
        result = batch_jobs.cancel_batch(batch_id, _batch_tenant_id(request))
    except ValueError:
        result = None
    except batch_jobs.BatchStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if result is None:
        raise HTTPException(status_code=404, detail="Verification batch not found.")
    return result


@app.delete("/v1/batches/{batch_id}", status_code=204)
def delete_verification_batch(batch_id: str, request: Request) -> Response:
    try:
        result = batch_jobs.delete_batch(batch_id, _batch_tenant_id(request))
    except ValueError:
        result = None
    except batch_jobs.BatchStoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if result is None:
        raise HTTPException(status_code=404, detail="Verification batch not found.")
    if not result:
        raise HTTPException(status_code=409, detail="Cancel or finish the verification batch before deleting it.")
    return Response(status_code=204)


@app.post("/v1/model-review")
def model_review(request: GroundedVerificationRequest) -> dict[str, Any]:
    request = _validated_request(request)
    try:
        return review_with_models(request.answer, request.policy_text(), request.question, grounding_service, nli_service,
                                  customer_context=request.customer_context,
                                  conversation=[turn.model_dump() for turn in request.conversation] if request.conversation else None,
                                  use_tier_a_decomposer=(request.use_tier_a_decomposer if request.use_tier_a_decomposer is not None
                                                         else os.environ.get("GROUNDED_TIER_A_DECOMPOSER") == "1"))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _validated_request(
    request: GroundedVerificationRequest, *, allow_inline: bool = False,
) -> GroundedVerificationRequest:
    """Apply the shared schema and reject request semantics the local pipeline lacks."""
    try:
        with pipeline_stage("grounded.request.validate", {"grounded.request.mode": request.mode or "audit"}):
            request = validate_request(request.model_dump(mode="json", exclude_unset=True))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if request.as_of is not None:
        raise HTTPException(status_code=501, detail="Historical policy resolution is not available in the local verifier.")
    if request.mode == "inline" and not allow_inline:
        raise HTTPException(status_code=501, detail="Inline delivery decisions are available at /v1/guardrail.")
    if request.mode == "ci":
        raise HTTPException(status_code=501, detail=f"The {request.mode} verification mode is not available yet.")
    if request.bot_context:
        raise HTTPException(status_code=501, detail="Bot-context comparison is not available in the local verifier.")
    return request


def _run_request_verification(request: GroundedVerificationRequest) -> dict[str, Any]:
    """Run the shared verifier with the same runtime options across API entry points."""
    use_tier_a = (request.use_tier_a_decomposer if request.use_tier_a_decomposer is not None
                  else os.environ.get("GROUNDED_TIER_A_DECOMPOSER") == "1")
    with pipeline_stage("grounded.verification.core", {
        "grounded.request.mode": request.mode or "audit",
        "grounded.verifier.tier_a_enabled": use_tier_a,
    }) as span:
        report = verify(
            request.answer, request.policy_text(), request.question,
            customer_context=request.customer_context,
            conversation=[turn.model_dump() for turn in request.conversation] if request.conversation else None,
            use_tier_a=use_tier_a,
        )
        if span is not None:
            span.set_attribute("grounded.verifier.claim_count", len(report["claims"]))
            span.set_attribute("grounded.verifier.answer_verdict", report["answer_verdict"])
        return report


@app.post("/v1/duration-comparison", response_model=DurationComparisonResponse, response_model_exclude_unset=True)
def duration_comparison(request: DurationComparisonRequest) -> dict[str, Any]:
    try:
        return compare_durations(request.claim.model_dump(), request.policy.model_dump())
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/ensemble-diagnostic")
def ensemble_diagnostic(request: GroundingDiagnosticRequest) -> dict[str, Any]:
    try:
        return diagnose_ensemble(grounding_service, nli_service, request.evidence, request.claim, chunked=request.chunked)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ModelUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail="Local model inference failed.") from error


@app.post("/v1/grounding-diagnostic")
def grounding_diagnostic(request: GroundingDiagnosticRequest) -> dict[str, Any]:
    try:
        return grounding_service.score(request.evidence, request.claim, chunked=request.chunked)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ModelUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail="Local grounding inference failed.") from error


@app.post("/v1/replay", response_model=GroundedReplayResponse, response_model_exclude_unset=True)
def replay(request: ReplayRequest) -> dict[str, Any]:
    try:
        return replay_report(request.report, request.request)
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/v1/snapshot-diff")
def snapshot_diff(request: SnapshotDiffRequest) -> dict[str, Any]:
    try:
        return compare_snapshots(request.before, request.after, request.before_rules, request.after_rules,
                                 request.impact_reviews)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/impact-reviews", response_model=ImpactReviewStoreResponse)
def save_impact_review(request: ImpactReviewStoreRequest, http_request: Request) -> dict[str, Any]:
    """Persist a validated dependency-only review in the authenticated tenant's store."""
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            saved = store_postgres_impact_review(tenant_id, request.review)
        else:
            saved = store_impact_review(_impact_review_store_path(http_request), request.review)
        return {"schema_version": "0.1", **saved}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to save the impact review.") from error


@app.get("/v1/impact-reviews", response_model=ImpactReviewListResponse)
def get_impact_reviews(
    http_request: Request,
    snapshot_id: str = Query(min_length=1, max_length=200),
) -> dict[str, Any]:
    """List candidate reviews for one snapshot from the authenticated tenant's store."""
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            reviews = load_postgres_impact_reviews(tenant_id, snapshot_id)
        else:
            database = _impact_review_store_path(http_request)
            reviews = load_impact_reviews(database, snapshot_id) if database.exists() else []
        return {"schema_version": "0.1", "snapshot_id": snapshot_id, "reviews": reviews,
                "count": len(reviews), "coverage_verified": False}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to read impact reviews.") from error


@app.delete("/v1/impact-reviews", response_model=ImpactReviewDeleteResponse)
def delete_impact_reviews(
    http_request: Request,
    before: AwareDatetime = Query(..., description="Delete this tenant's reviews recorded at or before this UTC instant."),
    limit: int = Query(default=1000, ge=1, le=10_000),
) -> dict[str, Any]:
    """Delete a bounded page of old reviews from only the authenticated tenant's store."""
    cutoff = before.astimezone(timezone.utc)
    if cutoff >= datetime.now(timezone.utc):
        raise HTTPException(status_code=422, detail="Retention cutoff must be in the past.")
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            deleted = delete_postgres_impact_reviews_before(tenant_id, cutoff, limit=limit)
        else:
            database = _impact_review_store_path(http_request)
            deleted = delete_impact_reviews_before(database, cutoff, limit=limit)
        return {"schema_version": "0.1", "cutoff": cutoff, "deleted": deleted,
                "audit_recorded": deleted > 0}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to apply impact-review retention.") from error


@app.get("/v1/impact-reviews/holds", response_model=ImpactReviewHoldListResponse)
def get_impact_review_holds(
    http_request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> dict[str, Any]:
    """List active legal holds for the authenticated tenant."""
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            holds = list_postgres_impact_review_holds(tenant_id, limit=limit, offset=offset)
        else:
            holds = list_impact_review_holds(_impact_review_store_path(http_request), limit=limit, offset=offset)
        entries = [{"schema_version": "0.1", "changed": False, **hold} for hold in holds]
        return {"schema_version": "0.1", "holds": entries, "count": len(entries)}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to list impact review holds.") from error


@app.get("/v1/impact-reviews/holds/audit", response_model=ImpactReviewHoldAuditResponse)
def get_impact_review_hold_audit(
    http_request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> dict[str, Any]:
    """List tenant-scoped immutable placement and release events."""
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            events = list_postgres_impact_review_hold_audit(tenant_id, limit=limit, offset=offset)
        else:
            events = list_impact_review_hold_audit(_impact_review_store_path(http_request), limit=limit, offset=offset)
        return {"schema_version": "0.1", "events": events, "count": len(events)}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to list impact review hold audit events.") from error


@app.get("/v1/impact-reviews/retention/audit", response_model=ImpactReviewRetentionAuditResponse)
def get_impact_review_retention_audit(
    http_request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> dict[str, Any]:
    """List tenant-scoped per-record deletion events for external audit export."""
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            events = list_postgres_impact_review_retention_audit(tenant_id, limit=limit, offset=offset)
        else:
            events = list_impact_review_retention_audit(_impact_review_store_path(http_request), limit=limit, offset=offset)
        return {"schema_version": "0.1", "events": events, "count": len(events)}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to list impact review retention audit events.") from error


@app.post("/v1/impact-reviews/holds", response_model=ImpactReviewHoldReceipt)
def place_impact_review_legal_hold(request: ImpactReviewHoldRequest, http_request: Request) -> dict[str, Any]:
    """Place a legal hold on one tenant review and record the authenticated credential ID."""
    actor = getattr(http_request.state, "api_key_id", None)
    if not isinstance(actor, str) or not actor:
        raise HTTPException(status_code=401, detail="Authenticated credential identity is missing.")
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            saved = place_postgres_impact_review_hold(tenant_id, request.digest, request.reason, actor)
        else:
            saved = place_impact_review_hold(_impact_review_store_path(http_request), request.digest, request.reason, actor)
        return {"schema_version": "0.1", **saved}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to place the impact review hold.") from error


@app.post("/v1/impact-reviews/holds/{digest}/release", response_model=ImpactReviewHoldReceipt)
def release_impact_review_legal_hold(
    digest: str, request: ImpactReviewHoldReleaseRequest, http_request: Request,
) -> dict[str, Any]:
    """Release a tenant review hold and append an audit record."""
    actor = getattr(http_request.state, "api_key_id", None)
    if not isinstance(actor, str) or not actor:
        raise HTTPException(status_code=401, detail="Authenticated credential identity is missing.")
    try:
        if os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL", "").strip():
            tenant_id = getattr(http_request.state, "tenant_id", None)
            if not isinstance(tenant_id, str):
                raise HTTPException(status_code=401, detail="Authenticated tenant identity is missing.")
            saved = release_postgres_impact_review_hold(tenant_id, digest, request.reason, actor)
        else:
            saved = release_impact_review_hold(_impact_review_store_path(http_request), digest, request.reason, actor)
        return {"schema_version": "0.1", **saved}
    except HTTPException:
        raise
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (OSError, RuntimeError) as error:
        raise HTTPException(status_code=503, detail="Unable to release the impact review hold.") from error


@app.post("/v1/publication-readiness")
def publication_readiness(request: PublicationReadinessRequest) -> dict[str, Any]:
    try:
        issues = validate_rule_set(
            request.snapshot, request.rules, as_of=request.as_of, for_publication=True,
            require_source_coverage_review=request.require_source_coverage_review,
        )
        citation_review = None
        if not validate_rules(request.rules, request.snapshot):
            citation_review = review_source_citations(request.snapshot, request.rules)
        return {
            "schema_version": "0.1",
            "snapshot_id": request.snapshot.get("snapshot_id"),
            "ready": not issues,
            "issues": issues,
            "reviewer_identities_authenticated": False,
            "signed_snapshot_published": False,
            "source_citation_review": citation_review,
        }
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/approval-message")
def policy_approval_message(request: ApprovalMessageRequest) -> dict[str, str]:
    """Prepare canonical policy bytes for signing by external reviewer tools."""
    try:
        return prepare_approval(
            request.snapshot, request.rules, request.as_of,
            require_source_coverage_review=request.require_source_coverage_review,
        )
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-publication")
def create_policy_publication(request: PolicyPublicationRequest) -> dict[str, Any]:
    """Create a verifiable envelope; this endpoint does not persist or deploy it."""
    try:
        if (request.registry is None) != (request.candidate_suite is None):
            raise ValueError("registry and candidate_suite must be supplied together for the reviewed test gate.")
        if request.registry is not None and request.candidate_suite is not None:
            test_run = run_reviewed_policy_tests(
                request.snapshot, request.rules, request.registry, request.candidate_suite,
                request.customer_context, request.as_of,
            )
            if not test_run["publication_gate_passed"]:
                raise HTTPException(status_code=409, detail={
                    "message": "Reviewed policy tests failed; publication was not created.",
                    "policy_test_run": test_run,
                })
        return create_publication(
            request.snapshot, request.rules, request.approvals, request.keyring, request.as_of,
            require_source_coverage_review=request.require_source_coverage_review,
        )
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-publication/verify")
def verify_policy_publication(request: VerifyPublicationRequest) -> dict[str, Any]:
    """Verify a signed envelope against the caller-supplied trusted keyring."""
    try:
        return verify_publication(request.publication, request.keyring)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-publication/proof")
def create_policy_publication_proof(request: PublicationProofRequest) -> dict[str, Any]:
    """Prove that a clause, rule, or claim binding belongs to a verified publication."""
    try:
        summary = verify_publication(request.publication, request.keyring)
        if summary["merkle_root"] is None:
            raise ValueError("Legacy version 1.0 publications do not contain an authenticated Merkle root.")
        proof = create_inclusion_proof(
            request.publication["snapshot"], request.publication["rules"], request.kind, request.item_id,
            include_claim_bindings=request.publication.get("schema_version") == "1.2",
        )
        return {
            "schema_version": "0.1", "bundle_hash": summary["bundle_hash"],
            "publication_hash": summary["publication_hash"], "merkle_root": summary["merkle_root"], "proof": proof,
        }
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-publication/proof/verify")
def verify_policy_publication_proof(request: VerifyPublicationProofRequest) -> dict[str, Any]:
    """Verify a Merkle path only after authenticating its root via publication signatures."""
    try:
        summary = verify_publication(request.publication, request.keyring)
        valid = verify_inclusion_proof(request.proof, summary["merkle_root"])
        return {
            "schema_version": "0.1", "valid": valid,
            "publication_hash": summary["publication_hash"], "bundle_hash": summary["bundle_hash"],
            "merkle_root": summary["merkle_root"], "kind": request.proof.get("kind"),
            "item_id": request.proof.get("item_id"),
        }
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/install")
def install_policy_store_publication(request: PolicyStoreInstallRequest, http_request: Request) -> dict[str, Any]:
    """Install a signed publication into the configured policy store."""
    root = _policy_store_root(http_request)
    try:
        return install_publication(root, request.publication, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/inspect")
def inspect_policy_store_history(request: PolicyStoreInspectRequest, http_request: Request) -> dict[str, Any]:
    """Verify configured policy history with the supplied reviewer keyring."""
    root = _policy_store_root(http_request)
    try:
        return inspect_policy_store(root, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/backup")
def backup_policy_store_history(request: PolicyStoreBackupRequest, http_request: Request) -> dict[str, Any]:
    """Verify and export the complete configured policy archive and activation ledger."""
    root = _policy_store_root(http_request)
    try:
        return export_policy_store(root, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/anchor", response_model=PolicyStoreAnchorResponse)
def create_policy_store_history_anchor(request: PolicyStoreAnchorRequest, http_request: Request) -> dict[str, Any]:
    """Create a verified checkpoint for one completed UTC day of policy history."""
    try:
        anchor_date = date.fromisoformat(request.anchor_date)
        if anchor_date.isoformat() != request.anchor_date:
            raise ValueError("Policy store anchor date must use canonical YYYY-MM-DD format.")
        return create_policy_store_anchor(_policy_store_root(http_request), anchor_date, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/anchor/verify", response_model=PolicyStoreAnchorVerificationResponse)
def verify_policy_store_history_anchor(
    request: PolicyStoreAnchorVerifyRequest, http_request: Request,
) -> dict[str, Any]:
    """Verify an externally retained policy-history checkpoint against the policy ledger."""
    try:
        return verify_policy_store_anchor(_policy_store_root(http_request), request.anchor, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/restore")
def restore_policy_store_history(request: PolicyStoreRestoreRequest, http_request: Request) -> dict[str, Any]:
    """Restore into an empty PostgreSQL tenant store or stage a filesystem restore."""
    active_root = _policy_store_root(http_request)
    try:
        if isinstance(active_root, PostgresPolicyStoreRoot):
            result = restore_policy_store(active_root, request.backup, request.keyring)
            return {**result, "restart_required": False}
        restore_base, target = _policy_store_restore_root(http_request)
        result = restore_policy_store(target, request.backup, request.keyring)
        return {**result, "configured_store_dir": str(restore_base), "restart_required": True}
    except FileExistsError as error:
        detail = ("The PostgreSQL tenant policy store must be empty before restore."
                  if isinstance(active_root, PostgresPolicyStoreRoot)
                  else "The configured recovery directory already contains a store.")
        raise HTTPException(status_code=409, detail=detail) from error
    except PostgresPolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="PostgreSQL policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store recovery is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/activate")
def activate_policy_store_publication(request: PolicyStoreActivateRequest, http_request: Request) -> dict[str, Any]:
    """Activate a previously stored publication in the configured policy store."""
    root = _policy_store_root(http_request)
    try:
        return activate_publication(root, request.publication_hash, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/resolve")
def resolve_policy_store_publication(request: PolicyStoreResolveRequest, http_request: Request) -> dict[str, Any]:
    """Resolve the signed publication active at a historical UTC timestamp."""
    root = _policy_store_root(http_request)
    try:
        return resolve_publication_at(root, request.timestamp, request.keyring)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/claim-diagnostic")
def diagnose_claim_against_historical_policy(
    request: PolicyStoreClaimDiagnosticRequest, http_request: Request,
) -> dict[str, Any]:
    try:
        return diagnose_published_claim_at(_policy_store_root(http_request), request.timestamp, request.keyring,
                                           request.claim, request.registry, request.customer_context)
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-store/phrase-diagnostic")
def diagnose_phrase_against_published_policy(
    request: PolicyStorePhraseDiagnosticRequest, http_request: Request,
) -> dict[str, Any]:
    try:
        return diagnose_published_phrase_at(
            _policy_store_root(http_request), request.timestamp, request.keyring,
            request.answer, request.customer_context,
        )
    except PolicyStoreLockTimeout as error:
        raise HTTPException(status_code=503, detail="Policy store is busy; retry the request.",
                            headers={"Retry-After": "1"}) from error
    except PostgresPolicyStoreError as error:
        raise HTTPException(status_code=503, detail="The PostgreSQL policy store is unavailable.",
                            headers={"Retry-After": "1"}) from error
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/snapshot-review")
def snapshot_review(request: SnapshotReviewRequest, http_request: Request) -> dict[str, Any]:
    try:
        return review_snapshot(request.snapshot, request.rules, request.answer, action=request.action,
                               index_path=_tenant_index_path(http_request, request.index_path) if request.index_path else None,
                               embedding_model_dir=_configured_embedding_model_dir(),
                               reranker_model_dir=_configured_reranker_model_dir(),
                               include_models=request.include_models, grounding_service=grounding_service, nli_service=nli_service,
                               bindings=request.bindings, customer_context=request.customer_context, as_of=request.as_of)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail="Unable to retrieve snapshot evidence.") from error


@app.post("/v1/evidence")
def inspect_evidence(request: EvidenceRequest) -> dict[str, Any]:
    try:
        snapshot = validate_draft_snapshot(request.snapshot)
        return close_evidence(snapshot, request.rules, request.clause_ids, request.action, request.max_depth)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/eval")
def evaluate(request: EvaluationRequest) -> dict[str, Any]:
    try:
        result = evaluate_suite(load_yaml(request.suite))
        if request.gates is not None:
            result["gates"] = evaluate_gates(result, load_yaml(request.gates))
        validate_evaluation_response(result)
        return result
    except (ValueError, TypeError, yaml.YAMLError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/review-agreement")
def review_agreement(request: ReviewAgreementRequest) -> dict[str, Any]:
    try:
        return compare_reviews(request.left, request.right)
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/review-adjudication")
def review_adjudication(request: ReviewAdjudicationRequest) -> dict[str, Any]:
    try:
        return adjudicate_reviews(request.left, request.right, request.adjudicator_id, request.decisions,
                                  request.answer_decisions)
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/review-adjudication/verify")
def verify_review_adjudication(request: ReviewAdjudicationVerifyRequest) -> dict[str, Any]:
    try:
        return verify_adjudication_artifact(request.artifact)
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/search")
def search(request: SearchRequest, http_request: Request) -> dict[str, Any]:
    try:
        with pipeline_stage("grounded.retrieval.search", {
            "grounded.retrieval.limit": request.limit,
        }) as span:
            result = search_index(
                request.snapshot, _tenant_index_path(http_request, request.index_path), request.query,
                request.limit, request.rules, request.action, _configured_embedding_model_dir(),
                _configured_reranker_model_dir(),
            )
            if span is not None:
                span.set_attribute("grounded.retrieval.engine", result["retrieval"])
                span.set_attribute("grounded.retrieval.match_count", result["match_count"])
                span.set_attribute("grounded.retrieval.candidate_count", len(result["candidates"]))
                span.set_attribute("grounded.retrieval.candidate_truncated", result["candidate_truncated"])
            return result
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/v1/retrieval-evaluation")
def evaluate_retrieval_endpoint(request: RetrievalEvaluationRequest, http_request: Request) -> dict[str, Any]:
    """Measure local snapshot retrieval against the supplied adjudicated query labels."""
    try:
        return evaluate_retrieval(
            request.snapshot, _tenant_index_path(http_request, request.index_path), request.dataset, request.ks,
            _configured_embedding_model_dir(), _configured_reranker_model_dir(),
        )
    except HTTPException:
        raise
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/v1/action-analysis")
def action_analysis(request: ActionAnalysisRequest) -> dict[str, Any]:
    try:
        validate_action_analysis_request(request.model_dump(mode="json"))
        result = analyze_action(request.snapshot, request.rules, request.subject, request.action,
                                request.object, request.customer_context, request.as_of, request.assumptions,
                                favorable_open_exceptions=request.favorable_open_exceptions,
                                required_exception_ids=request.required_exception_ids,
                                assume_exceptions_absent=request.assume_exceptions_absent,
                                assumption_alternatives=request.assumption_alternatives)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    try:
        return cast(dict[str, Any], validate_action_analysis_response(result))
    except ValueError as error:
        raise RuntimeError("Action analysis produced a response outside its shared contract.") from error


@app.post("/v1/claim-diagnostic")
def claim_diagnostic(request: ClaimDiagnosticRequest) -> dict[str, Any]:
    try:
        return diagnose_claim(request.snapshot, request.rules, request.claim, request.registry,
                              request.customer_context, request.as_of)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-test-candidates")
def policy_test_candidates(request: PolicyTestGenerationRequest) -> dict[str, Any]:
    try:
        return generate_policy_test_candidates(request.snapshot, request.rules, request.registry,
                                               request.customer_context, request.as_of)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-tests/run")
def run_policy_tests(request: ReviewedPolicyTestRunRequest) -> dict[str, Any]:
    try:
        return run_reviewed_policy_tests(
            request.snapshot, request.rules, request.registry, request.candidate_suite,
            request.customer_context, request.as_of,
        )
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/policy-clause-span")
def edit_policy_clause_span(request: PolicyClauseSpanEditRequest) -> dict[str, Any]:
    try:
        snapshot, rules = adjust_draft_clause_span(
            request.snapshot, request.rules, request.clause_id, request.start, request.end,
        )
        return {"snapshot": snapshot, "rules": rules}
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
