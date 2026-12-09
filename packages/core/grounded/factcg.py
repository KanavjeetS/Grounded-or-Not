"""Opt-in, local-only FactCG support-scoring benchmark.

Raw scores are uncalibrated research output, not verification verdicts.
"""

from hashlib import sha256
import json
import math
import platform
from pathlib import Path
import time
from typing import Any


MODEL_ID = "yaxili96/FactCG-DeBERTa-v3-Large"
REVISION = "0430e3509dbd28d2dff7a117c0eae25359ff3e80"
ARTIFACT_HASHES = {
    "config.json": "6cd7a7f11c44516a4a8e4378514ee0c18e4bf5fa252857fd56254db2e4279184",
    "tokenizer.json": "05402ffae6dd382a8491b1d29bfc139bec5d332662e86a026f433ce54c25c202",
    "tokenizer_config.json": "557b3d33d3f41b81ad769244e506549e98a1857d41dd58160aacd4d98d710b5a",
    "special_tokens_map.json": "9463f61e1b109a8eb4688b829260d7c6b1e6dff04c98ff7269bb89e2b92369b9",
    "added_tokens.json": "dc046d04c9b0ada7ae6f1dc89c465801799acdf0c9a6aab8c15a1b2d5ca4e91f",
    "spm.model": "c679fbf93643d19aab7ee10c0b99e460bdbc02fedf34b92b05af343b4af586fd",
    "model.safetensors": "379a343d1ca25c9dfe24ae149f76cc958ea4f09c00dae88bd49bbbf58c749d5e",
}
MAX_TOKENS = 512


def artifact_manifest_sha256(hashes: dict[str, str]) -> str:
    """Fingerprint a pinned filename-to-SHA-256 manifest deterministically."""
    encoded = json.dumps(hashes, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest()


def validate_benchmark_cases(cases: list[dict[str, Any]]) -> None:
    """Validate a FactCG case set without loading model artifacts."""
    if not isinstance(cases, list) or not cases:
        raise ValueError("The FactCG benchmark requires a nonempty case list.")
    seen: set[str] = set()
    for case in cases:
        if (not isinstance(case, dict) or set(case) != {"id", "evidence", "claim", "supported"} or
            not isinstance(case["id"], str) or not case["id"].strip() or case["id"] in seen or
            any(not isinstance(case[key], str) or not case[key].strip() for key in ("evidence", "claim")) or
            type(case["supported"]) is not bool):
            raise ValueError("Each FactCG case needs a unique ID, evidence, claim and boolean supported label.")
        seen.add(case["id"])


def validate_artifacts(directory: Path, hashes: dict[str, str] | None = None) -> None:
    """Verify the exact required local files before loading executable model code."""
    for name, expected in (ARTIFACT_HASHES if hashes is None else hashes).items():
        path = directory / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing or linked model artifact: {name}.")
        digest = sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"Model artifact hash mismatch: {name}.")


class FactCGScorer:
    """Run the upstream instruction template with fixed CPU, precision and batch size."""

    def __init__(self, directory: Path):
        validate_artifacts(directory)
        try:
            import torch  # type: ignore[import-not-found]
            import transformers  # type: ignore[import-not-found]
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as error:
            raise RuntimeError("Install the optional benchmark dependencies to run FactCG.") from error
        self.torch = torch
        self.runtime = {"python": platform.python_version(), "platform": platform.platform(),
                        "processor": platform.processor(), "torch": torch.__version__,
                        "transformers": transformers.__version__,
                        "artifact_manifest_sha256": artifact_manifest_sha256(ARTIFACT_HASHES)}
        torch.set_num_threads(1)
        torch.use_deterministic_algorithms(True)
        self.tokenizer = AutoTokenizer.from_pretrained(str(directory), local_files_only=True, trust_remote_code=False, use_fast=True)
        self.model = AutoModelForSequenceClassification.from_pretrained(
            str(directory), local_files_only=True, trust_remote_code=False, use_safetensors=True).to("cpu").eval()
        if self.model.config.num_labels != 2:
            raise ValueError("FactCG must have exactly two output labels.")

    def _encode(self, evidence: str, claim: str) -> Any:
        prompt = (f'{evidence}\n\nChoose your answer: based on the paragraph above can we conclude that "{claim}"?'
                  '\n\nOPTIONS:\n- Yes\n- No\nI think the answer is ')
        return self.tokenizer(prompt, truncation=False, return_tensors="pt")

    def fits(self, evidence: str, claim: str) -> bool:
        return bool(self._encode(evidence, claim)["input_ids"].shape[1] <= MAX_TOKENS)

    def score(self, evidence: str, claim: str) -> float:
        encoded = self._encode(evidence, claim)
        if encoded["input_ids"].shape[1] > MAX_TOKENS:
            raise ValueError("Evidence and claim exceed the benchmark token limit; no truncation was performed.")
        with self.torch.inference_mode():
            logits = self.model(**encoded).logits
            score = float(self.torch.softmax(logits, dim=-1)[0, 1].item())
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise RuntimeError("FactCG returned an invalid score.")
        return score


def benchmark_cases(cases: list[dict[str, Any]], scorer: Any, threshold: float = 0.5) -> dict[str, Any]:
    """Score labelled evidence/claim pairs without storing their text in output."""
    if (not isinstance(cases, list) or not cases or type(threshold) not in (int, float) or
        not math.isfinite(threshold) or not 0 <= threshold <= 1):
        raise ValueError("Cases must be nonempty and the threshold must be finite and between zero and one.")
    validate_benchmark_cases(cases)
    rows: list[dict[str, Any]] = []
    for case in cases:
        started = time.perf_counter()
        score = scorer.score(case["evidence"], case["claim"])
        elapsed = (time.perf_counter() - started) * 1000
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("Scorer returned an invalid score.")
        rows.append({"id": case["id"], "supported": case["supported"], "score": score,
                     "predicted_supported": score >= threshold, "latency_ms": round(elapsed, 2)})
    correct = sum(row["supported"] == row["predicted_supported"] for row in rows)
    result: dict[str, Any] = {"schema_version": "0.1", "model": MODEL_ID, "revision": REVISION, "device": "cpu", "threads": 1,
            "threshold": threshold, "threshold_status": "uncalibrated_benchmark_only", "cases": rows,
            "accuracy": correct / len(rows), "evaluated": len(rows)}
    if hasattr(scorer, "runtime"):
        result["runtime"] = scorer.runtime
    return result
