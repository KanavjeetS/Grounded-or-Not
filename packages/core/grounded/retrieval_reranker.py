"""Opt-in local Qwen3 cross-encoder for candidate ordering only."""

from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version as package_version
import os
from pathlib import Path
from typing import Any

from grounded.serialization import load_json


MODEL_ID = "Qwen/Qwen3-Reranker-0.6B"
MODEL_REVISION = "e61197ed45024b0ed8a2d74b80b4d909f1255473"
INSTRUCTION = "Given a policy question, rank policy passages that contain the governing evidence needed to answer it"
MAX_LENGTH = 8192
BATCH_SIZE = 4
PINNED_FILE_HASH_PARTS = {
    "model.safetensors": ("27cd75a405b9c1b4", "6b59abfd88aaa209", "e6fed2a1972cde9b", "70e7659537c5e65b"),
    "tokenizer.json": ("aeb13307a71acd8f", "e81861d94ad54ab6", "89df773318809eed", "3cbe794b4492dae4"),
}
PINNED_FILE_HASHES = {name: "".join(parts) for name, parts in PINNED_FILE_HASH_PARTS.items()}
PREFIX = (
    '<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the Instruct provided. '
    'Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
)
SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


def _file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@lru_cache(maxsize=2)
def artifact_digest(model_dir_text: str) -> str:
    root = Path(model_dir_text).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Reranker model path must be a local directory.")
    try:
        config = load_json((root / "config.json").read_text(encoding="utf-8"))
        sidecar = load_json((root / "grounded-model.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as error:
        raise ValueError("Reranker directory must contain Qwen3 config.json and grounded-model.json.") from error
    if not isinstance(config, dict) or config.get("model_type") != "qwen3":
        raise ValueError("Reranking requires a local Qwen3 causal-language-model artifact.")
    if (not isinstance(sidecar, dict) or sidecar.get("model_id") != MODEL_ID
            or sidecar.get("revision") != MODEL_REVISION
            or sidecar.get("files_sha256_parts") != {name: list(parts) for name, parts in PINNED_FILE_HASH_PARTS.items()}):
        raise ValueError("Local model sidecar does not match the pinned Qwen3 Reranker revision.")
    digest = sha256()
    verified: set[str] = set()
    files = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Reranker artifacts must not contain symbolic links.")
        if not path.is_file():
            continue
        relative_path = path.relative_to(root)
        if relative_path.parts[:2] == (".cache", "huggingface"):
            continue
        relative_name = relative_path.as_posix()
        relative = relative_name.encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        file_hash = sha256()
        with path.open("rb") as file:
            for block in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(block)
                file_hash.update(block)
        if relative_name in PINNED_FILE_HASHES:
            if file_hash.hexdigest() != PINNED_FILE_HASHES[relative_name]:
                raise ValueError(f"Model file {path.name} does not match the pinned upstream revision.")
            verified.add(relative_name)
        files += 1
    if not files or verified != set(PINNED_FILE_HASHES):
        raise ValueError("Reranker directory is missing files required by the pinned Qwen3 revision.")
    return "sha256:" + digest.hexdigest()


@lru_cache(maxsize=2)
def _load_model(model_dir_text: str) -> tuple[Any, Any, int, int, list[int], list[int]]:
    try:
        transformers = import_module("transformers")
        import_module("torch")
    except ImportError as error:
        raise RuntimeError("Local reranking requires the 'retrieval' extra (uv sync --extra retrieval).") from error
    root = Path(model_dir_text)
    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        tokenizer = transformers.AutoTokenizer.from_pretrained(
            str(root), local_files_only=True, trust_remote_code=False, padding_side="left",
        )
        tokenizer.pad_token = tokenizer.eos_token
        model = transformers.AutoModelForCausalLM.from_pretrained(
            str(root), local_files_only=True, trust_remote_code=False,
        ).to("cpu").eval()
        yes_id = tokenizer.convert_tokens_to_ids("yes")
        no_id = tokenizer.convert_tokens_to_ids("no")
        if not isinstance(yes_id, int) or not isinstance(no_id, int) or yes_id == no_id:
            raise ValueError("Qwen3 tokenizer is missing distinct yes/no relevance tokens.")
        prefix_ids = tokenizer.encode(PREFIX, add_special_tokens=False)
        suffix_ids = tokenizer.encode(SUFFIX, add_special_tokens=False)
        return tokenizer, model, yes_id, no_id, prefix_ids, suffix_ids
    except Exception as error:
        raise RuntimeError("Unable to load the local Qwen3 reranker artifact.") from error


def rerank_candidates(query: str, candidates: list[dict[str, Any]], model_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Reorder a bounded set of already retrieved candidates; never assigns claim verdicts."""
    if not candidates:
        return [], {"model_id": MODEL_ID, "model_revision": MODEL_REVISION,
                    "model_sha256": artifact_digest(str(model_dir.expanduser().resolve(strict=True))),
                    "instruction": INSTRUCTION, "score": "softmax_probability_yes", "candidate_count": 0,
                    "candidate_limit": 100, "max_length": MAX_LENGTH, "batch_size": BATCH_SIZE,
                    "truncation": "longest_first",
                    "runtime": {"transformers": package_version("transformers"), "torch": package_version("torch")}}
    model_path = model_dir.expanduser().resolve(strict=True)
    fingerprint = artifact_digest(str(model_path))
    tokenizer, model, yes_id, no_id, prefix_ids, suffix_ids = _load_model(str(model_path))
    torch = import_module("torch")
    formatted = [
        f"<Instruct>: {INSTRUCTION}\n<Query>: {query}\n<Document>: {candidate['text']}"
        for candidate in candidates
    ]
    probabilities: list[float] = []
    try:
        for offset in range(0, len(formatted), BATCH_SIZE):
            inputs = tokenizer(
                formatted[offset:offset + BATCH_SIZE], padding=False, truncation="longest_first",
                max_length=MAX_LENGTH - len(prefix_ids) - len(suffix_ids), return_attention_mask=False,
            )
            for index, tokens in enumerate(inputs["input_ids"]):
                inputs["input_ids"][index] = prefix_ids + tokens + suffix_ids
            batch = tokenizer.pad(inputs, padding=True, return_tensors="pt", max_length=MAX_LENGTH)
            batch = {key: value.to("cpu") for key, value in batch.items()}
            with torch.inference_mode():
                logits = model(**batch).logits[:, -1, :]
                probabilities.extend(torch.softmax(logits[:, [no_id, yes_id]], dim=-1)[:, 1].tolist())
    except Exception as error:
        raise RuntimeError("Unable to score retrieval candidates with the local Qwen3 reranker.") from error
    if len(probabilities) != len(candidates) or any(not 0.0 <= value <= 1.0 for value in probabilities):
        raise RuntimeError("Reranker returned invalid relevance probabilities.")
    reranked = []
    for candidate, probability in zip(candidates, probabilities, strict=True):
        reranked.append({**candidate, "retrieval_score": candidate["score"], "score": round(probability, 8),
                         "reranker_score": round(probability, 8)})
    reranked.sort(key=lambda item: (-item["reranker_score"], item["clause"]))
    return reranked, {
        "model_id": MODEL_ID, "model_revision": MODEL_REVISION, "model_sha256": fingerprint,
        "instruction": INSTRUCTION, "score": "softmax_probability_yes", "candidate_count": len(candidates),
        "candidate_limit": 100, "max_length": MAX_LENGTH, "batch_size": BATCH_SIZE,
        "truncation": "longest_first",
        "runtime": {"transformers": package_version("transformers"), "torch": package_version("torch")},
    }
