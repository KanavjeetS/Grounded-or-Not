"""Offline, opt-in ModernBERT three-way NLI benchmark."""

import math
import platform
import time
from pathlib import Path
from typing import Any

from grounded.factcg import artifact_manifest_sha256, validate_artifacts


MODEL_ID = "tasksource/ModernBERT-large-nli"
REVISION = "ca476cb923a8637073d4ceb0f19f7fc236e260d4"
LABELS = ("entailment", "neutral", "contradiction")
MAX_TOKENS = 2048
ARTIFACT_HASHES = {
    "config.json": "97a0f2b487b248bb2fe2b9b4a7b699b162cccca7649605a92c68f184a7ba0a55",
    "tokenizer.json": "05c5c40d6a7c23400de4486f6cb365b9a858de6da81bdcbfe1aff016d2a2cc23",
    "tokenizer_config.json": "9654072f7c873161814043cf08cb5ed72f71d0b935abcd4e267935cb34352c21",
    "special_tokens_map.json": "ea97ecdbcc73713039d8d64dbb05e3689495c96657fbd9a18f5bed381be81049",
    "model.safetensors": "f56738ff6d17e2c4b28eac0969290cc5325be886a7be069ddc2c6d69128f1e2a",
}


def validate_nli_cases(cases: list[dict[str, Any]]) -> None:
    """Validate an NLI case set without loading model artifacts."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("The NLI benchmark requires a nonempty case list.")
    seen: set[str] = set()
    for case in cases:
        if (not isinstance(case, dict) or set(case) != {"id", "evidence", "claim", "expected"} or
            not isinstance(case["id"], str) or not case["id"].strip() or case["id"] in seen or
            any(not isinstance(case[key], str) or not case[key].strip() for key in ("evidence", "claim")) or
            not isinstance(case["expected"], str) or case["expected"] not in LABELS):
            raise ValueError("Each NLI case needs a unique ID, evidence, claim and valid expected label.")
        seen.add(case["id"])


class ModernBertScorer:
    """Run pinned NLI artifacts with one CPU thread and no network access."""

    def __init__(self, directory: Path):
        validate_artifacts(directory, ARTIFACT_HASHES)
        try:
            import torch  # type: ignore[import-not-found]
            import transformers  # type: ignore[import-not-found]
            from transformers import AutoConfig, AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as error:
            raise RuntimeError("Install the separate benchmark-nli dependencies to run ModernBERT.") from error
        self.torch = torch
        self.runtime = {"python": platform.python_version(), "platform": platform.platform(),
                        "processor": platform.processor(), "torch": torch.__version__,
                        "transformers": transformers.__version__,
                        "artifact_manifest_sha256": artifact_manifest_sha256(ARTIFACT_HASHES)}
        torch.set_num_threads(1)
        torch.use_deterministic_algorithms(True)
        config = AutoConfig.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False)
        if tuple(config.id2label.get(i, "").lower() for i in range(3)) != LABELS or config.num_labels != 3:
            raise ValueError("ModernBERT label mapping does not match the pinned NLI contract.")
        config.reference_compile = False
        self.tokenizer = AutoTokenizer.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False, use_fast=True)
        model, loading = AutoModelForSequenceClassification.from_pretrained(
            str(directory), config=config, local_files_only=True, trust_remote_code=False,
            use_safetensors=True, attn_implementation="eager", output_loading_info=True)
        if loading.get("missing_keys") or loading.get("mismatched_keys") or loading.get("error_msgs"):
            raise ValueError("The pinned checkpoint did not load all required NLI model weights.")
        self.model = model.to("cpu").eval()

    def score(self, evidence: str, claim: str) -> dict[str, float]:
        encoded = self.tokenizer(evidence, claim, truncation=False, return_tensors="pt")
        if encoded["input_ids"].shape[1] > MAX_TOKENS:
            raise ValueError("Evidence and claim exceed the NLI token limit; no truncation was performed.")
        with self.torch.inference_mode():
            logits = self.model(**encoded).logits
            values = self.torch.softmax(logits, dim=-1)[0].tolist()
        if len(values) != 3 or any(not math.isfinite(value) or not 0 <= value <= 1 for value in values):
            raise RuntimeError("ModernBERT returned invalid scores.")
        return dict(zip(LABELS, values))


def benchmark_nli(cases: list[dict[str, Any]], scorer: Any) -> dict[str, Any]:
    """Measure three-way predictions on caller-labelled pairs; retain no input text."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("The NLI benchmark requires a nonempty case list.")
    validate_nli_cases(cases)
    rows: list[dict[str, Any]] = []
    confusion: dict[str, dict[str, int]] = {
        expected: {predicted: 0 for predicted in LABELS} for expected in LABELS
    }
    for case in cases:
        start = time.perf_counter()
        scores = scorer.score(case["evidence"], case["claim"])
        elapsed = (time.perf_counter() - start) * 1000
        if (not isinstance(scores, dict) or set(scores) != set(LABELS) or
            any(type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1 for value in scores.values()) or
            abs(sum(scores.values()) - 1) > 1e-5):
            raise ValueError("Scorer returned invalid NLI probabilities.")
        predicted = max(LABELS, key=lambda label: scores[label])
        confusion[case["expected"]][predicted] += 1
        rows.append({"id": case["id"], "expected": case["expected"], "scores": scores,
                     "predicted": predicted, "latency_ms": round(elapsed, 2)})
    result: dict[str, Any] = {"schema_version": "0.1", "model": MODEL_ID, "revision": REVISION, "device": "cpu", "threads": 1,
              "decision_status": "uncalibrated_benchmark_only", "cases": rows, "confusion": confusion,
              "accuracy": sum(confusion[label][label] for label in LABELS) / len(rows), "evaluated": len(rows)}
    if hasattr(scorer, "runtime"):
        result["runtime"] = scorer.runtime
    return result
