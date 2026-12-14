"""Typed Python models and validation for the shared verification report."""

import json
from functools import lru_cache
from importlib.resources import files
from typing import Annotated, Any, Literal

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from grounded.normalization import extract_durations
from grounded.money import extract_money
from grounded.dates import extract_dates
from grounded.conditions import extract_condition_spans
from grounded.quantities import extract_quantities
from grounded.surface_markers import extract_surface_markers
from grounded.decomposition_guards import extract_context_references


ClaimVerdict = Literal[
    "SUPPORTED", "CONDITION_OMITTED", "CONTRADICTED", "UNSUPPORTED",
    "OFF_TOPIC", "NOT_CHECKWORTHY", "ABSTAIN",
]
AnswerVerdict = Literal["GROUNDED", "PARTIALLY_GROUNDED", "POLICY_VIOLATION", "NEEDS_REVIEW"]
Materiality = Literal["money", "time_limit", "eligibility", "legal_right", "procedure", "informational"]
Span = tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class Duration(ContractModel):
    model_config = ConfigDict(extra="forbid")

    value: int | None = Field(default=None, ge=0)
    range: Span | None = None
    unit: Literal["calendar_day", "business_day"]
    comparator: Literal["<", "<=", ">", ">=", "=="] | None
    anchor: Literal["delivery", "purchase", "request", "order"] | None
    span: Span
    anchor_span: Span | None
    text: str = Field(min_length=1)

    @model_validator(mode="after")
    def exactly_one_value_form(self) -> "Duration":
        if (self.value is None) == (self.range is None):
            raise ValueError("A duration needs exactly one of value or range.")
        if self.range is not None and self.range[0] > self.range[1]:
            raise ValueError("A duration range must be ordered from minimum to maximum.")
        return self


class SurfaceMarker(ContractModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["modality", "negation", "quantifier", "money", "date", "quantity"]
    text: str = Field(min_length=1)
    span: Span


class MoneyAmount(ContractModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(pattern=r"^-?\d+(?:\.\d+)?$")
    currency: Literal["USD", "CAD", "AUD", "EUR", "GBP", "INR", "JPY"] | None
    text: str = Field(min_length=1)
    span: Span


class CalendarDate(ContractModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    text: str = Field(min_length=1)
    span: Span


class QuantitySlot(ContractModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(pattern=r"^-?\d+(?:\.\d+)?$")
    comparator: Literal["<", "<=", ">", ">=", "=="] | None
    unit: Literal["item", "product", "order", "attempt", "customer", "account", "payment", "person", "user", "claim", "ticket", "percent"] | None
    text: str = Field(min_length=1)
    span: Span


class Evidence(ContractModel):
    clause: str = Field(min_length=1)
    role: Literal["primary", "exception", "override", "definition", "sibling"]
    text: str
    chars: Span | None = None


class Candidate(ContractModel):
    model_config = ConfigDict(extra="forbid")

    clause: str = Field(min_length=1)
    text: str = Field(min_length=1)
    chars: Span


class CandidateRetrieval(ContractModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["exhaustive_paragraphs"]
    status: Literal["complete", "limit_exceeded"]
    total_clauses: int = Field(ge=0)
    candidates: list[Candidate] = Field(max_length=200)


class ClaimSlots(ContractModel):
    durations: list[Duration] | None = None
    markers: list[SurfaceMarker] | None = None
    amounts: list[MoneyAmount] | None = None
    dates: list[CalendarDate] | None = None
    quantities: list[QuantitySlot] | None = None


class ContextReference(ContractModel):
    kind: Literal["personal_reference", "demonstrative_reference", "spatial_reference", "temporal_reference"]
    text: str = Field(min_length=1)
    span: Span


class SyntacticSlot(ContractModel):
    role: Literal["subject", "predicate", "object"]
    text: str = Field(min_length=1)
    span: Span


class Claim(ContractModel):
    claim_id: str = Field(min_length=1)
    text: str
    claim_kind: Literal["factual_candidate", "instruction", "pleasantry", "question_back", "hedge", "unclassified"] | None = None
    classification_method: Literal[
        "exact_surface_allowlist", "terminal_question_mark", "leading_imperative_allowlist",
        "surface_hedge_marker", "conservative_default", "empty_candidate",
    ] | None = None
    source_text: str | None = Field(default=None, min_length=1)
    answer_span: Span
    condition_spans: list[Span] | None = None
    context_references: list[ContextReference] | None = None
    syntactic_slots: list[SyntacticSlot] | None = None
    verdict: ClaimVerdict
    materiality: Materiality | None
    slots: ClaimSlots | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    decided_by: str | None = None
    evidence: list[Evidence]
    no_evidence_reason: str | None = Field(default=None, min_length=1)
    candidate_retrieval: CandidateRetrieval | None = None
    rule_trace: dict[str, object] | None = None

    @model_validator(mode="after")
    def has_evidence_or_reason(self) -> "Claim":
        if self.verdict != "NOT_CHECKWORTHY" and not self.evidence and not self.no_evidence_reason:
            raise ValueError("A scored claim needs evidence or a no-evidence reason.")
        return self

    @model_validator(mode="after")
    def classification_fields_are_paired(self) -> "Claim":
        if (self.claim_kind is None) != (self.classification_method is None):
            raise ValueError("claim_kind and classification_method must be supplied together.")
        return self


class Finding(ContractModel):
    fact: str
    clause: str
    materiality: Materiality


class Segmentation(ContractModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal[
        "full_answer_fallback", "provisional_sentence_boundaries", "provisional_list_boundaries",
        "dependency_parser_candidates",
    ]
    reason: str = Field(min_length=1)


class Provenance(ContractModel):
    snapshot: str
    pipeline: str
    degraded: bool
    config_hash: str | None = None
    models: dict[str, str] | None = None
    hardware_class: str | None = None
    trace_id: str | None = None
    report_hash: str | None = None


class GroundedVerificationReport(ContractModel):
    schema_version: Literal["2.0"]
    sample: bool | None = None
    report_id: str = Field(min_length=1)
    answer: str
    answer_verdict: AnswerVerdict
    risk_score: float | None = Field(ge=0, le=100)
    claims: list[Claim]
    segmentation: Segmentation | None = None
    missing_required_facts: list[Finding]
    provenance: Provenance

    @model_validator(mode="after")
    def spans_match_report_text(self) -> "GroundedVerificationReport":
        """Enforce the shared half-open Unicode code-point span contract."""
        parser_used = (
            self.segmentation is not None
            and self.segmentation.method == "dependency_parser_candidates"
        )
        if parser_used and not (self.provenance.models and "tier_a_decomposer" in self.provenance.models):
            raise ValueError("Dependency-parser candidates require their model identity in report provenance.")
        claim_spans: list[tuple[int, int, str]] = []
        claim_ids: set[str] = set()
        for claim in self.claims:
            if claim.claim_id in claim_ids:
                raise ValueError(f"Duplicate claim ID {claim.claim_id!r} in verification report.")
            claim_ids.add(claim.claim_id)
            if claim.syntactic_slots and not parser_used:
                raise ValueError("Syntactic role proposals require dependency-parser segmentation.")
            start, end = claim.answer_span
            expected_source = claim.source_text if claim.source_text is not None else claim.text
            if start > end or end > len(self.answer) or self.answer[start:end] != expected_source:
                raise ValueError(f"Claim {claim.claim_id!r} answer_span does not select its exact text.")
            claim_spans.append((start, end, claim.claim_id))
            for condition_start, condition_end in claim.condition_spans or []:
                if (condition_start > condition_end or condition_start < start or condition_end > end
                        or self.answer[condition_start:condition_end].strip() == ""):
                    raise ValueError(f"Claim {claim.claim_id!r} condition span is outside its exact source text.")
            for reference in claim.context_references or []:
                reference_start, reference_end = reference.span
                if (reference_start < start or reference_end > end or reference_start >= reference_end
                        or self.answer[reference_start:reference_end] != reference.text):
                    raise ValueError(f"Claim {claim.claim_id!r} context reference does not select its exact source text.")
            for slot in claim.syntactic_slots or []:
                slot_start, slot_end = slot.span
                if (slot_start < start or slot_end > end or slot_start >= slot_end
                        or self.answer[slot_start:slot_end] != slot.text):
                    raise ValueError(f"Claim {claim.claim_id!r} syntactic slot does not select its exact source text.")
            durations = claim.slots.durations if claim.slots and claim.slots.durations else []
            markers = claim.slots.markers if claim.slots and claim.slots.markers else []
            for duration in durations:
                duration_start, duration_end = duration.span
                if (duration_start > duration_end or duration_start < start or duration_end > end
                        or duration_end > len(self.answer)
                        or self.answer[duration_start:duration_end] != duration.text):
                    raise ValueError(f"Claim {claim.claim_id!r} duration span does not select its exact text.")
                if duration.anchor_span is not None:
                    anchor_start, anchor_end = duration.anchor_span
                    if (anchor_start > anchor_end or anchor_start < start or anchor_end > end
                            or anchor_end > len(self.answer)
                            or self.answer[anchor_start:anchor_end].casefold() != duration.anchor):
                        raise ValueError(f"Claim {claim.claim_id!r} duration anchor_span is inconsistent.")
            for marker in markers:
                marker_start, marker_end = marker.span
                if (marker_start > marker_end or marker_start < start or marker_end > end
                        or marker_end > len(self.answer) or self.answer[marker_start:marker_end] != marker.text):
                    raise ValueError(f"Claim {claim.claim_id!r} marker span does not select its exact text.")
            amounts = claim.slots.amounts if claim.slots and claim.slots.amounts else []
            for amount in amounts:
                amount_start, amount_end = amount.span
                if (amount_start > amount_end or amount_start < start or amount_end > end
                        or amount_end > len(self.answer)
                        or self.answer[amount_start:amount_end] != amount.text):
                    raise ValueError(f"Claim {claim.claim_id!r} money span does not select its exact text.")
            dates = claim.slots.dates if claim.slots and claim.slots.dates else []
            for calendar_date in dates:
                date_start, date_end = calendar_date.span
                if (date_start > date_end or date_start < start or date_end > end
                        or date_end > len(self.answer)
                        or self.answer[date_start:date_end] != calendar_date.text):
                    raise ValueError(f"Claim {claim.claim_id!r} date span does not select its exact text.")
            quantities = claim.slots.quantities if claim.slots and claim.slots.quantities else []
            for quantity in quantities:
                quantity_start, quantity_end = quantity.span
                if (quantity_start > quantity_end or quantity_start < start or quantity_end > end
                        or quantity_end > len(self.answer)
                        or self.answer[quantity_start:quantity_end] != quantity.text):
                    raise ValueError(f"Claim {claim.claim_id!r} quantity span does not select its exact text.")
            if claim.slots is not None:
                source_conditions = [
                    [offset + start, offset_end + start]
                    for offset, offset_end in extract_condition_spans(expected_source)
                ]
                if claim.condition_spans is not None and [
                    list(span) for span in claim.condition_spans
                ] != source_conditions:
                    raise ValueError(f"Claim {claim.claim_id!r} condition spans are incomplete or inconsistent with source text.")
                source_references = [
                    {**reference, "span": [offset + start, offset_end + start]}
                    for reference in extract_context_references(expected_source)
                    for offset, offset_end in [reference["span"]]
                ]
                actual_references = [item.model_dump(mode="json") for item in claim.context_references or []]
                if claim.context_references is not None and actual_references != source_references:
                    raise ValueError(f"Claim {claim.claim_id!r} context references are incomplete or inconsistent with source text.")
                source_durations = extract_durations(expected_source)
                for source_duration in source_durations:
                    source_duration["span"] = [offset + start for offset in source_duration["span"]]
                    if source_duration["anchor_span"] is not None:
                        source_duration["anchor_span"] = [offset + start for offset in source_duration["anchor_span"]]
                source_markers = extract_surface_markers(expected_source)
                for source_marker in source_markers:
                    source_marker["span"] = [offset + start for offset in source_marker["span"]]
                source_amounts = extract_money(expected_source)
                for source_amount in source_amounts:
                    source_amount["span"] = [offset + start for offset in source_amount["span"]]
                source_dates = extract_dates(expected_source)
                for source_date in source_dates:
                    source_date["span"] = [offset + start for offset in source_date["span"]]
                source_quantities = extract_quantities(expected_source)
                for source_quantity in source_quantities:
                    source_quantity["span"] = [offset + start for offset in source_quantity["span"]]
                actual_durations = []
                if claim.slots.durations is not None:
                    for item in claim.slots.durations:
                        actual = item.model_dump(mode="json")
                        if actual["value"] is None:
                            del actual["value"]
                        if actual["range"] is None:
                            del actual["range"]
                        actual_durations.append(actual)
                if claim.slots.durations is not None and actual_durations != source_durations:
                    raise ValueError(f"Claim {claim.claim_id!r} duration slots are incomplete or inconsistent with source text.")
                actual_markers = [item.model_dump(mode="json") for item in claim.slots.markers or []]
                if claim.slots.markers is not None and actual_markers != source_markers:
                    raise ValueError(f"Claim {claim.claim_id!r} surface marker slots are incomplete or inconsistent with source text.")
                actual_amounts = [item.model_dump(mode="json") for item in claim.slots.amounts or []]
                if claim.slots.amounts is not None and actual_amounts != source_amounts:
                    raise ValueError(f"Claim {claim.claim_id!r} money slots are incomplete or inconsistent with source text.")
                actual_dates = [item.model_dump(mode="json") for item in claim.slots.dates or []]
                if claim.slots.dates is not None and actual_dates != source_dates:
                    raise ValueError(f"Claim {claim.claim_id!r} date slots are incomplete or inconsistent with source text.")
                actual_quantities = [item.model_dump(mode="json") for item in claim.slots.quantities or []]
                if claim.slots.quantities is not None and actual_quantities != source_quantities:
                    raise ValueError(f"Claim {claim.claim_id!r} quantity slots are incomplete or inconsistent with source text.")
        previous_end = 0
        for start, end, claim_id in sorted(claim_spans):
            if start < previous_end:
                raise ValueError(f"Claim {claim_id!r} answer_span overlaps another claim.")
            previous_end = end
        return self


class GuardrailDelivery(ContractModel):
    """Bounded action contract for the provisional buffered guardrail."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    action: Literal["allow", "block", "handoff"]
    reason: Literal[
        "grounded", "policy_violation", "verification_incomplete", "verification_degraded", "unknown_verdict",
    ]
    provisional: Literal[True]
    answer_verdict: AnswerVerdict | None
    report_id: str | None


class GuardrailResponse(ContractModel):
    """Shared structured response for POST /v1/guardrail."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    report: GroundedVerificationReport
    delivery: GuardrailDelivery


class GroundedReplayResponse(ContractModel):
    """Integrity result for local or historical signed-policy replay."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    expected_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    actual_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    matched: bool
    pipeline: str = Field(min_length=1)
    scope: Literal["local_current_pipeline", "historical_signed_publication"]
    degraded: bool
    replica_guarantee_verified: Literal[False]
    resolved_at: AwareDatetime | None = None
    publication_hash: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    snapshot_id: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def identity_matches_replay_scope(self) -> "GroundedReplayResponse":
        if self.matched != (self.expected_hash == self.actual_hash):
            raise ValueError("Replay matched status must agree with the report hashes.")
        identity_present = self.resolved_at is not None and self.publication_hash is not None and self.snapshot_id is not None
        identity_absent = self.resolved_at is None and self.publication_hash is None and self.snapshot_id is None
        if (self.scope == "historical_signed_publication" and not identity_present
                or self.scope == "local_current_pipeline" and not identity_absent):
            raise ValueError("Replay identity fields must match the declared replay scope.")
        return self


class InlinePolicyDocument(ContractModel):
    name: str = Field(min_length=1, max_length=500)
    text: str = Field(min_length=1, max_length=1_000_000)


class ConversationTurn(ContractModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=100_000)


class ActiveGuardrailRequest(BaseModel):
    """Verification input that resolves policy only from the trusted tenant store."""

    model_config = ConfigDict(extra="forbid")
    answer: str = Field(min_length=1, max_length=100_000)
    question: str = Field(default="", max_length=100_000)
    conversation: list[ConversationTurn] | None = None
    customer_context: dict[str, object] | None = None
    use_tier_a_decomposer: bool | None = Field(default=None, strict=True)
    resolved_at: AwareDatetime | None = None


class ActivePhraseBindingReference(ContractModel):
    model_config = ConfigDict(extra="forbid")
    binding_id: str = Field(min_length=1, max_length=200)
    phrase: str = Field(min_length=1, max_length=2000)
    reviewer_ids: list[str] = Field(min_length=2, max_length=20)


class SignedPhraseDiagnosticDependencies(ContractModel):
    """Candidate source references for policy diff; never a coverage assertion."""

    model_config = ConfigDict(extra="forbid")
    method: Literal["signed_phrase_diagnostic_dependencies"]
    coverage_verified: Literal[False]
    binding_ids: list[str] = Field(min_length=1, max_length=1)
    binding_phrases: list[str] = Field(min_length=1, max_length=1)
    required_fact_ids: list[str] = Field(default_factory=list, max_length=1000)
    rules: list[str] = Field(max_length=1000)
    clauses: list[str] = Field(max_length=1000)


class ActivePolicyImpactClaim(ContractModel):
    """One exact signed phrase match with incomplete candidate dependencies."""

    model_config = ConfigDict(extra="forbid")
    claim_id: str = Field(min_length=1)
    action: str | None
    clauses: list[str] = Field(max_length=1000)
    rules: list[str] = Field(max_length=1000)
    binding_ids: list[str] = Field(min_length=1, max_length=1)
    binding_phrases: list[str] = Field(min_length=1, max_length=1)
    required_fact_ids: list[str] = Field(default_factory=list, max_length=1000)


class ActivePolicyImpactDependencies(ContractModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["signed_phrase_diagnostic_dependencies"]
    coverage_verified: Literal[False]
    claims: list[ActivePolicyImpactClaim] = Field(max_length=25)


class ActivePolicyImpactReview(ContractModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: str = Field(min_length=1, max_length=200)
    diagnostics_truncated: bool
    dependencies: ActivePolicyImpactDependencies


class ActivePolicyDiagnostic(ContractModel):
    """Candidate or applied structured result attached to a signed phrase match."""

    model_config = ConfigDict(extra="forbid")
    claim_id: str = Field(min_length=1)
    diagnostic_status: Literal[
        "VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE", "VERIFIED_SIGNED_EXACT_PHRASE_POLICY",
    ]
    answer_verdict: AnswerVerdict
    binding: ActivePhraseBindingReference
    claim_diagnostic: dict[str, Any]
    dependencies: SignedPhraseDiagnosticDependencies | None = None
    phrase_binding_verified: Literal[True]
    binding_review_record_signed: Literal[True]
    reviewer_identities_authenticated: Literal[False]
    policy_coverage_verified: bool

    @model_validator(mode="after")
    def diagnostic_state_matches_coverage(self) -> "ActivePolicyDiagnostic":
        applied = self.diagnostic_status == "VERIFIED_SIGNED_EXACT_PHRASE_POLICY"
        if applied != self.policy_coverage_verified or (not applied and self.answer_verdict != "NEEDS_REVIEW"):
            raise ValueError("Active policy diagnostic state does not match its coverage gate.")
        return self


class SignedSourceCoverageSummary(ContractModel):
    """Completeness of signed source-clause dispositions, not semantic coverage."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    complete: bool
    source_clause_count: int = Field(ge=0, strict=True)
    reviewed_clause_count: int = Field(ge=0, strict=True)
    approved_clause_count: int = Field(ge=0, strict=True)
    governing_clause_count: int = Field(ge=0, strict=True)
    non_governing_clause_count: int = Field(ge=0, strict=True)
    unresolved_clause_count: int = Field(ge=0, strict=True)
    unresolved_clause_ids: list[str] = Field(max_length=100)
    unresolved_clause_ids_truncated: bool
    semantic_policy_coverage_verified: Literal[False]

    @model_validator(mode="after")
    def source_review_counts_are_consistent(self) -> "SignedSourceCoverageSummary":
        if (self.reviewed_clause_count < self.approved_clause_count
                or self.reviewed_clause_count > self.source_clause_count
                or self.approved_clause_count > self.source_clause_count
                or self.governing_clause_count + self.non_governing_clause_count > self.reviewed_clause_count
                or self.unresolved_clause_count < len(self.unresolved_clause_ids)
                or self.unresolved_clause_ids_truncated != (self.unresolved_clause_count > len(self.unresolved_clause_ids))
                or self.complete != (self.unresolved_clause_count == 0
                                     and self.approved_clause_count == self.source_clause_count)):
            raise ValueError("Signed source coverage counts are inconsistent.")
        return self


class ActivePolicyCoverageSummary(ContractModel):
    """Exact phrase counts and the all-claims signed-policy coverage gate."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.2"]
    answer_claim_count: int = Field(ge=0, strict=True)
    uniquely_bound_claim_count: int = Field(ge=0, strict=True)
    ambiguous_binding_claim_count: int = Field(ge=0, strict=True)
    unbound_claim_count: int = Field(ge=0, strict=True)
    exact_phrase_matching_only: Literal[True]
    required_facts_registry_verified: bool
    active_required_fact_count: int = Field(ge=0, strict=True)
    policy_coverage_verified: bool
    source_review: SignedSourceCoverageSummary

    @model_validator(mode="after")
    def match_counts_cover_answer_claims(self) -> "ActivePolicyCoverageSummary":
        if (self.uniquely_bound_claim_count + self.ambiguous_binding_claim_count +
                self.unbound_claim_count != self.answer_claim_count):
            raise ValueError("Phrase-match counts must sum to the answer claim count.")
        if (self.policy_coverage_verified and (
                not self.source_review.complete or self.answer_claim_count == 0
                or self.uniquely_bound_claim_count != self.answer_claim_count
                or self.ambiguous_binding_claim_count != 0 or self.unbound_claim_count != 0
                or not self.required_facts_registry_verified)):
            raise ValueError("Verified policy coverage requires complete source review and one exact binding per claim.")
        return self


class ActiveGuardrailResponse(ContractModel):
    """Guardrail report bound to a verified tenant publication."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["0.1"]
    tenant_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    resolved_at: AwareDatetime
    publication_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    snapshot_id: str = Field(min_length=1, max_length=200)
    report: GroundedVerificationReport
    delivery: GuardrailDelivery
    policy_diagnostics: list[ActivePolicyDiagnostic] = Field(default_factory=list, max_length=25)
    policy_diagnostics_truncated: bool = False
    policy_coverage: ActivePolicyCoverageSummary
    impact_review: ActivePolicyImpactReview | None = None

    @model_validator(mode="after")
    def applied_policy_diagnostics_match_report(self) -> "ActiveGuardrailResponse":
        applied = self.policy_coverage.policy_coverage_verified
        if applied:
            if (self.policy_diagnostics_truncated
                    or len(self.policy_diagnostics) != self.policy_coverage.answer_claim_count
                    or any(item.diagnostic_status != "VERIFIED_SIGNED_EXACT_PHRASE_POLICY"
                           or item.answer_verdict != self.report.answer_verdict
                           for item in self.policy_diagnostics)):
                raise ValueError("Applied policy diagnostics must cover every claim and match the report verdict.")
        elif any(item.diagnostic_status == "VERIFIED_SIGNED_EXACT_PHRASE_POLICY"
                 for item in self.policy_diagnostics):
            raise ValueError("A policy verdict cannot be applied without complete answer coverage.")
        return self


class GroundedVerificationRequest(BaseModel):
    """Typed request contract shared with schemas/request.schema.json."""

    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1, max_length=100_000)
    policy_set: str | list[InlinePolicyDocument]
    question: str = Field(default="", max_length=100_000)
    conversation: list[ConversationTurn] | None = None
    customer_context: dict[str, object] | None = None
    bot_context: list[str] | None = None
    as_of: AwareDatetime | None = None
    mode: Literal["audit", "inline", "ci"] | None = None
    use_tier_a_decomposer: bool | None = Field(default=None, strict=True)

    @field_validator("policy_set")
    @classmethod
    def policy_set_is_nonempty(
        cls, value: str | list[InlinePolicyDocument]
    ) -> str | list[InlinePolicyDocument]:
        if isinstance(value, str):
            if not value:
                raise ValueError("Policy text must not be empty.")
        elif not value:
            raise ValueError("At least one inline policy document is required.")
        return value

    def policy_text(self) -> str:
        if isinstance(self.policy_set, str):
            return self.policy_set
        return "\n\n".join(f"## {document.name}\n{document.text}" for document in self.policy_set)


@lru_cache(maxsize=1)
def _report_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("report.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema)


def validate_report(value: object) -> GroundedVerificationReport:
    """Validate a report against JSON Schema and return its typed Python model."""
    errors = list(_report_validator().iter_errors(value))
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "report"
        raise ValueError(f"Invalid verification report at {location}: {first.message}")
    return GroundedVerificationReport.model_validate(value)


@lru_cache(maxsize=1)
def _request_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("request.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_request(value: dict[str, object]) -> GroundedVerificationRequest:
    """Validate an API request against the shared JSON Schema and Python model."""
    errors = list(_request_validator().iter_errors(value))
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "request"
        raise ValueError(f"Invalid verification request at {location}: {first.message}")
    return GroundedVerificationRequest.model_validate(value)


@lru_cache(maxsize=1)
def _action_analysis_request_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("action-analysis-request.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_action_analysis_request(value: object) -> dict[str, object]:
    """Validate the structured draft-action request against its shared schema."""
    errors = list(_action_analysis_request_validator().iter_errors(value))
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "request"
        raise ValueError(f"Invalid action analysis request at {location}: {first.message}")
    if not isinstance(value, dict):
        raise ValueError("Invalid action analysis request: expected an object.")
    return value


@lru_cache(maxsize=1)
def _action_analysis_response_validator() -> Draft202012Validator:
    schema = json.loads(files("grounded").joinpath("action-analysis-response.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_action_analysis_response(value: object) -> dict[str, object]:
    """Validate the structured draft-action response against its shared schema."""
    errors = list(_action_analysis_response_validator().iter_errors(value))
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "response"
        raise ValueError(f"Invalid action analysis response at {location}: {first.message}")
    if not isinstance(value, dict):
        raise ValueError("Invalid action analysis response: expected an object.")
    return value
