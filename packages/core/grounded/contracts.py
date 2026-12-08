"""Typed Python models and validation for the shared verification report."""

import json
from functools import lru_cache
from importlib.resources import files
from typing import Annotated, Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, model_validator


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

    value: int = Field(ge=0)
    unit: Literal["calendar_day", "business_day"]
    comparator: Literal["<", "<=", ">", ">=", "=="] | None
    anchor: Literal["delivery", "purchase", "request", "order"] | None
    span: Span
    anchor_span: Span | None
    text: str = Field(min_length=1)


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


class Claim(ContractModel):
    claim_id: str = Field(min_length=1)
    text: str
    answer_span: Span
    verdict: ClaimVerdict
    materiality: Materiality | None
    slots: ClaimSlots | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    decided_by: str | None = None
    evidence: list[Evidence]
    no_evidence_reason: str | None = Field(default=None, min_length=1)
    candidate_retrieval: CandidateRetrieval | None = None
    rule_trace: dict | None = None

    @model_validator(mode="after")
    def has_evidence_or_reason(self):
        if self.verdict != "NOT_CHECKWORTHY" and not self.evidence and not self.no_evidence_reason:
            raise ValueError("A scored claim needs evidence or a no-evidence reason.")
        return self


class Finding(ContractModel):
    fact: str
    clause: str
    materiality: Materiality


class Segmentation(ContractModel):
    model_config = ConfigDict(extra="forbid")

    method: Literal["full_answer_fallback", "provisional_sentence_boundaries"]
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
