"""Local development API for the shared verification pipeline."""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from grounded.verifier import verify


class VerifyRequest(BaseModel):
    policy: str = Field(min_length=1, max_length=1_000_000)
    answer: str = Field(min_length=1, max_length=100_000)
    question: str = Field(default="", max_length=100_000)


app = FastAPI(title="Grounded local development API", version="0.1.0")


@app.post("/v1/verify")
def verify_answer(request: VerifyRequest) -> dict:
    try:
        return verify(request.answer, request.policy, request.question)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
