"""Local development API for the shared verification pipeline."""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from grounded.verifier import verify
from grounded.evidence import close_evidence
from grounded.policy import validate_draft_snapshot


class VerifyRequest(BaseModel):
    policy: str = Field(min_length=1, max_length=1_000_000)
    answer: str = Field(min_length=1, max_length=100_000)
    question: str = Field(default="", max_length=100_000)


class EvidenceRequest(BaseModel):
    snapshot: dict
    rules: dict
    clause_ids: list[str] = Field(default_factory=list, max_length=100)
    action: str | None = Field(default=None, max_length=500)
    max_depth: int = Field(default=2, ge=0, le=10)


app = FastAPI(title="Grounded local development API", version="0.1.0")


@app.post("/v1/verify")
def verify_answer(request: VerifyRequest) -> dict:
    try:
        return verify(request.answer, request.policy, request.question)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/v1/evidence")
def inspect_evidence(request: EvidenceRequest) -> dict:
    try:
        snapshot = validate_draft_snapshot(request.snapshot)
        return close_evidence(snapshot, request.rules, request.clause_ids, request.action, request.max_depth)
    except (ValueError, KeyError, TypeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
