"""Explicit, uncalibrated local support-score diagnostics."""

import math
from pathlib import Path
from threading import Lock

from grounded.factcg import MODEL_ID, REVISION, FactCGScorer


class ModelUnavailable(RuntimeError):
    """The optional local model is not configured or could not be loaded."""


def score_support(scorer, evidence: str, claim: str) -> dict:
    """Score a caller-selected evidence/claim pair without assigning a verdict."""
    if not isinstance(evidence, str) or not evidence.strip() or not isinstance(claim, str) or not claim.strip():
        raise ValueError("Evidence and claim must be nonempty strings.")
    score = scorer.score(evidence, claim)
    if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1:
        raise RuntimeError("The grounding model returned an invalid score.")
    return {"schema_version": "0.1", "model": MODEL_ID, "revision": REVISION, "device": "cpu",
            "score": score, "score_type": "uncalibrated_support", "verdict": None,
            "evidence_scope": "caller_selected", "calibrated": False}


class LocalGroundingService:
    """Load one configured model lazily and serialize requests in this process."""

    def __init__(self, model_directory: str | None, factory=FactCGScorer):
        self.model_directory = Path(model_directory) if model_directory and model_directory.strip() else None
        self.factory = factory
        self.scorer = None
        self.lock = Lock()

    def score(self, evidence: str, claim: str) -> dict:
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
            return score_support(self.scorer, evidence, claim)
