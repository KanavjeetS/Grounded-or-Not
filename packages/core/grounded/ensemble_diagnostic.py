"""Opt-in comparison of independent, uncalibrated local model signals."""

import math
from pathlib import Path
from threading import Lock
from typing import Any

from grounded.grounding_diagnostic import ModelUnavailable
from grounded.modernbert import LABELS, MODEL_ID, REVISION, ModernBertScorer


class LocalNliService:
    """Load one configured NLI model on demand, serializing inference per process."""

    def __init__(self, model_directory: str | None, factory: Any = ModernBertScorer) -> None:
        self.model_directory = Path(model_directory) if model_directory and model_directory.strip() else None
        self.factory = factory
        self.scorer: Any = None
        self.lock = Lock()

    def score(self, evidence: str, claim: str) -> dict[str, Any]:
        if not isinstance(evidence, str) or not evidence.strip() or not isinstance(claim, str) or not claim.strip():
            raise ValueError("Evidence and claim must be nonempty strings.")
        if self.model_directory is None:
            raise ModelUnavailable("Local NLI is disabled; configure GROUNDED_NLI_MODEL_DIR on the API server.")
        with self.lock:
            if self.scorer is None:
                try:
                    self.scorer = self.factory(self.model_directory)
                except (OSError, ValueError, RuntimeError, ImportError) as error:
                    raise ModelUnavailable("Unable to load the configured local NLI model and dependencies.") from error
            scores = self.scorer.score(evidence, claim)
        if (not isinstance(scores, dict) or set(scores) != set(LABELS) or
            any(type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1 for value in scores.values()) or
            abs(sum(scores.values()) - 1) > 1e-5):
            raise RuntimeError("The NLI model returned invalid scores.")
        return {"model": MODEL_ID, "revision": REVISION, "device": "cpu", "scores": scores,
                "calibrated": False}


def diagnose_ensemble(
    grounding_service: Any, nli_service: Any, evidence: str, claim: str, *, chunked: bool = False
) -> dict[str, Any]:
    """Return two independent scores for one caller-selected pair, without a verdict."""
    if grounding_service.model_directory is None:
        raise ModelUnavailable("Local grounding is disabled; configure GROUNDED_FACTCG_MODEL_DIR on the API server.")
    if nli_service.model_directory is None:
        raise ModelUnavailable("Local NLI is disabled; configure GROUNDED_NLI_MODEL_DIR on the API server.")
    nli = nli_service.score(evidence, claim)
    support = grounding_service.score(evidence, claim, chunked=chunked)
    return {"schema_version": "0.1", "evidence_scope": "caller_selected", "calibrated": False,
            "verdict": None, "support": support, "nli": nli}
