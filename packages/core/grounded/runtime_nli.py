"""Explicit operator opt-in to a bounded local CPU model. Never authorizes delivery."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore
from typing import Any
import unicodedata

from grounded.entailment import (
    EntailmentStage, NliEntailmentBackend, UNCALIBRATED_NLI_THRESHOLDS,
    UnsupportedLexicalText, apply_entailment_stage,
)
from grounded.modernbert import MODEL_ID, REVISION

PROFILE = f"local-cpu-nli-screen-v1:{MODEL_ID}@{REVISION}"
ADMISSION = BoundedSemaphore(1)
FAILURE = f"{PROFILE}/unavailable"


def _covered(text: str) -> bool:
    # Conservative script coverage only; not a language classifier.
    letters = [c for c in unicodedata.normalize("NFKC", text).lower() if c.isalpha()]
    return bool(letters) and all("a" <= c <= "z" for c in letters)


class _Scores:
    def __init__(self, rows: dict[tuple[str, str], dict[str, float]]):
        self.rows = rows

    def score(self, evidence: str, claim: str) -> dict[str, float]:
        if not _covered(evidence) or not _covered(claim):
            raise UnsupportedLexicalText("Outside provisional script coverage.")
        return self.rows[(evidence, claim)]


def _infer(pairs: list[tuple[str, str]]) -> tuple[str, dict[tuple[str, str], dict[str, float]]]:
    """Run only with configured, locally pinned assets and a shared admission lock."""
    if sys.platform != "linux" or not ADMISSION.acquire(blocking=False):
        raise RuntimeError("NLI worker is unavailable or saturated.")
    try:
        import fcntl
        interpreter = Path(os.environ.get("GROUNDED_NLI_SCREEN_PYTHON", ""))
        directory = Path(os.environ.get("GROUNDED_NLI_SCREEN_MODELS", ""))
        lock = Path(os.environ.get("GROUNDED_NLI_SCREEN_LOCK", ""))
        if not all(p.is_absolute() for p in (interpreter, directory, lock)):
            raise ValueError("Model profile is not explicitly configured.")
        if not interpreter.is_file() or not directory.is_dir() or not lock.parent.is_dir():
            raise ValueError("Model profile paths are unavailable.")
        # Operators create and isolate this lock directory, shared by workers on one host.
        with lock.open("a+b") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            env = {"PATH": os.defpath, "LANG": "C.UTF-8", "HOME": str(lock.parent),
                   "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                   "CUDA_VISIBLE_DEVICES": "", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
                   "TOKENIZERS_PARALLELISM": "false", "OPENBLAS_NUM_THREADS": "1"}
            run = subprocess.run(
                [str(interpreter), "-I", str(Path(__file__).with_name("runtime_nli_worker.py")), str(directory)],
                input=json.dumps(pairs), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=60, env=env, check=True,
            )
        result = json.loads(run.stdout)
        if not isinstance(result, dict) or len(result["scores"]) != len(pairs):
            raise ValueError("Unexpected local inference response.")
        identity = PROFILE + "/" + sha256(json.dumps(result["runtime"], sort_keys=True).encode()).hexdigest()
        return identity, dict(zip(pairs, result["scores"], strict=True))
    finally:
        ADMISSION.release()


def runtime_model_screen(report: dict[str, Any]) -> dict[str, Any]:
    retrieval: dict[str, Any] = next((c["candidate_retrieval"] for c in report["claims"]
                      if isinstance(c.get("candidate_retrieval"), dict)), {})
    paragraphs = retrieval.get("candidates", []) if retrieval.get("status") == "complete" else []
    pending = [c for c in report["claims"] if c["verdict"] == "ABSTAIN" and c["claim_kind"] == "factual_candidate"]
    budget_ok = len(paragraphs) * len(pending) <= 4
    pairs = list(dict.fromkeys((p["text"], c["text"]) for p in paragraphs for c in pending
                               if budget_ok and _covered(p["text"]) and _covered(c["text"])))
    identity = FAILURE
    rows: dict[tuple[str, str], dict[str, float]] = {}
    if pairs and sum(len(p) + len(c) for p, c in pairs) <= 12_000:
        try:
            identity, rows = _infer(pairs)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError):
            # No lexical fallback, no leaks, no request text or paths in error messages.
            pass
    stage = EntailmentStage(NliEntailmentBackend(_Scores(rows), identity),
                            UNCALIBRATED_NLI_THRESHOLDS, emit_support=False)
    return apply_entailment_stage(report, stage)
