"""Explicit, uncalibrated local support-score diagnostics."""

import math
from pathlib import Path
from threading import Lock
from typing import Any

from grounded.factcg import MODEL_ID, REVISION, FactCGScorer
from grounded.policy import text_paragraphs


MAX_CHUNKS = 32


class ModelUnavailable(RuntimeError):
    """The optional local model is not configured or could not be loaded."""


def evidence_chunks(scorer: Any, evidence: str, claim: str) -> list[list[int]]:
    """Build deterministic non-overlapping chunks without truncating non-whitespace text."""
    if not scorer.fits("", claim):
        raise ValueError("The claim exceeds the model token limit without evidence.")
    def trim(start: int, end: int) -> tuple[int, int]:
        while start < end and evidence[start].isspace():
            start += 1
        while end > start and evidence[end - 1].isspace():
            end -= 1
        return start, end

    pieces: list[list[int]] = []
    for paragraph in text_paragraphs(evidence):
        pending = [tuple(paragraph["chars"])]
        while pending:
            start, end = trim(*pending.pop())
            if start == end:
                continue
            if scorer.fits(evidence[start:end], claim):
                pieces.append([start, end])
                if len(pieces) > 1000:
                    raise ValueError("Evidence exceeds the chunk planning limit.")
                continue
            if end - start < 2:
                raise ValueError("The claim and even the smallest evidence chunk exceed the model token limit.")
            middle = (start + end) // 2
            left = evidence.rfind(" ", start + 1, middle + 1)
            right = evidence.find(" ", middle, end - 1)
            choices = [position for position in (left, right) if start < position < end]
            split = min(choices, key=lambda position: (abs(position - middle), position)) if choices else middle
            pending.extend([(split, end), (start, split)])
            if len(pending) > MAX_CHUNKS:
                raise ValueError(f"Evidence requires more than {MAX_CHUNKS} chunks.")

    chunks: list[list[int]] = []
    for start, end in pieces:
        if chunks and scorer.fits(evidence[chunks[-1][0]:end], claim):
            chunks[-1][1] = end
        else:
            chunks.append([start, end])
        if len(chunks) > MAX_CHUNKS:
            raise ValueError(f"Evidence requires more than {MAX_CHUNKS} chunks.")
    return chunks


def score_support(scorer: Any, evidence: str, claim: str, *, chunked: bool = False) -> dict[str, Any]:
    """Score a caller-selected evidence/claim pair without assigning a verdict."""
    if not isinstance(evidence, str) or not evidence.strip() or not isinstance(claim, str) or not claim.strip():
        raise ValueError("Evidence and claim must be nonempty strings.")
    spans = evidence_chunks(scorer, evidence, claim) if chunked else [[0, len(evidence)]]
    scored: list[dict[str, Any]] = []
    for start, end in spans:
        score = scorer.score(evidence[start:end], claim)
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1:
            raise RuntimeError("The grounding model returned an invalid score.")
        scored.append({"chars": [start, end], "score": score})
    best = max(range(len(scored)), key=lambda index: scored[index]["score"])
    result: dict[str, Any] = {"schema_version": "0.1", "model": MODEL_ID, "revision": REVISION, "device": "cpu",
              "score": scored[best]["score"], "score_type": "uncalibrated_support", "verdict": None,
              "evidence_scope": "caller_selected", "calibrated": False}
    if chunked:
        result.update({"aggregation": "max", "chunks": scored, "best_chunk": best})
    return result


class LocalGroundingService:
    """Load one configured model lazily and serialize requests in this process."""

    def __init__(self, model_directory: str | None, factory: Any = FactCGScorer) -> None:
        self.model_directory = Path(model_directory) if model_directory and model_directory.strip() else None
        self.factory = factory
        self.scorer: Any = None
        self.lock = Lock()

    def score(self, evidence: str, claim: str, *, chunked: bool = False) -> dict[str, Any]:
        if not isinstance(evidence, str) or not evidence.strip() or not isinstance(claim, str) or not claim.strip():
            raise ValueError("Evidence and claim must be nonempty strings.")
        if self.model_directory is None:
            raise ModelUnavailable("Local grounding is disabled; configure GROUNDED_FACTCG_MODEL_DIR on the API server.")
        with self.lock:
            if self.scorer is None:
                try:
                    self.scorer = self.factory(self.model_directory)
                except (OSError, ValueError, RuntimeError, ImportError) as error:
                    raise ModelUnavailable("Unable to load the configured local FactCG model and dependencies.") from error
            return score_support(self.scorer, evidence, claim, chunked=chunked)
