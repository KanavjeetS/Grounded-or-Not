"""Opt-in, local-only dense clause retrieval for Qwen3 Embedding artifacts."""

from __future__ import annotations

from hashlib import sha256
from functools import lru_cache
from importlib import import_module
import os
from pathlib import Path
import sqlite3
from typing import Any

from grounded.serialization import load_json


ENGINE = "qwen3-embedding-local"
MODEL_FAMILY = "Qwen3-Embedding"
MODEL_ID = "Qwen/Qwen3-Embedding-0.6B"
MODEL_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
INSTRUCTION = "Given a policy question, retrieve the policy passages that answer it"
POOLING = "last-token"
PINNED_FILE_HASH_PARTS = {
    "model.safetensors": (
        "0437e45c94563b09", "e13cb7a64478fc40", "6947a93cb34a7e05", "870fc8dcd48e23fd",
    ),
    "tokenizer.json": (
        "def76fb086971c78", "67b829c23a26261e", "38d9d74e02139253", "b38aeb9df8b4b50a",
    ),
}
PINNED_FILE_HASHES = {name: "".join(parts) for name, parts in PINNED_FILE_HASH_PARTS.items()}


def _file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as artifact:
        for block in iter(lambda: artifact.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@lru_cache(maxsize=2)
def _artifact_digest(model_dir_text: str) -> str:
    model_dir = Path(model_dir_text)
    root = model_dir.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Embedding model path must be a local directory.")
    try:
        model_config = load_json((root / "config.json").read_text(encoding="utf-8"))
        artifact_metadata = load_json((root / "grounded-model.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as error:
        raise ValueError("Embedding model directory must contain Qwen3 config.json and grounded-model.json.") from error
    if not isinstance(model_config, dict) or model_config.get("model_type") != "qwen3":
        raise ValueError("Dense retrieval requires a local Qwen3 Embedding model artifact.")
    if (not isinstance(artifact_metadata, dict)
            or artifact_metadata.get("model_id") != MODEL_ID
            or artifact_metadata.get("revision") != MODEL_REVISION
            or artifact_metadata.get("files_sha256_parts") != {
                name: list(parts) for name, parts in PINNED_FILE_HASH_PARTS.items()
            }):
        raise ValueError("Local model sidecar does not match the pinned Qwen3 Embedding model revision.")
    try:
        modules = load_json((root / "modules.json").read_text(encoding="utf-8"))
        pooling = load_json((root / "1_Pooling" / "config.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as error:
        raise ValueError("Qwen3 artifact must include its Sentence Transformers module and pooling configs.") from error
    if (not isinstance(modules, list) or not isinstance(pooling, dict)
            or pooling.get("pooling_mode_lasttoken") is not True or pooling.get("include_prompt") is not True):
        raise ValueError("Qwen3 artifact must use Sentence Transformers last-token pooling.")
    digest = sha256()
    files = 0
    verified_files: set[str] = set()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Embedding model artifacts must not contain symbolic links.")
        if not path.is_file():
            continue
        relative_path = path.relative_to(root)
        if relative_path.parts[:2] == (".cache", "huggingface"):
            continue
        relative_name = relative_path.as_posix()
        relative = relative_name.encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        file_digest = sha256()
        with path.open("rb") as artifact:
            for block in iter(lambda: artifact.read(1024 * 1024), b""):
                digest.update(block)
                file_digest.update(block)
        expected_file_digest = PINNED_FILE_HASHES.get(relative_name)
        if expected_file_digest is not None and file_digest.hexdigest() != expected_file_digest:
            raise ValueError(f"Model file {path.name} does not match the pinned upstream revision.")
        if expected_file_digest is not None:
            verified_files.add(relative_name)
        files += 1
    if not files:
        raise ValueError("Embedding model directory contains no files.")
    if verified_files != set(PINNED_FILE_HASHES):
        raise ValueError("Model directory is missing files required by the pinned Qwen3 revision.")
    return "sha256:" + digest.hexdigest()


@lru_cache(maxsize=2)
def _load_model(model_dir_text: str) -> Any:
    model_dir = Path(model_dir_text)
    try:
        sentence_transformers = import_module("sentence_transformers")
        model_class = sentence_transformers.SentenceTransformer
    except ImportError as error:
        raise RuntimeError("Dense retrieval requires the 'retrieval' extra (uv sync --extra retrieval).") from error
    try:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        return model_class(
            str(model_dir),
            device="cpu",
            local_files_only=True,
            trust_remote_code=False,
            model_kwargs={"trust_remote_code": False},
        )
    except Exception as error:
        raise RuntimeError("Unable to load the local embedding model artifact.") from error


def build_dense_index(clauses: list[dict[str, Any]], directory: Path, model_dir: Path) -> dict[str, Any]:
    """Encode snapshot clauses locally and write a content-checked vector index."""
    import numpy as np

    model_path = model_dir.expanduser().resolve(strict=True)
    artifact_digest = _artifact_digest(str(model_path))
    if not clauses:
        raise ValueError("Dense retrieval requires at least one policy clause.")
    model = _load_model(str(model_path))
    try:
        vectors = model.encode_document(
            [clause["text"] for clause in clauses],
            batch_size=16,
            show_progress_bar=False,
            convert_to_numpy=True,
            normalize_embeddings=True,
        )
    except Exception as error:
        raise RuntimeError("Unable to encode policy clauses with the local embedding model.") from error
    matrix = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[0] != len(clauses) or matrix.shape[1] < 1 or not np.isfinite(matrix).all():
        raise RuntimeError("Embedding model returned an invalid vector matrix.")
    if not np.allclose(np.linalg.norm(matrix, axis=1), 1.0, atol=1e-4):
        raise RuntimeError("Embedding model did not produce normalized vectors.")

    directory.mkdir()
    database = directory / "dense.sqlite3"
    try:
        with sqlite3.connect(database) as connection:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("CREATE TABLE vectors (clause_id TEXT PRIMARY KEY, vector BLOB NOT NULL)")
            connection.executemany(
                "INSERT INTO vectors(clause_id, vector) VALUES (?, ?)",
                [(clause["clause_id"], vector.tobytes()) for clause, vector in zip(clauses, matrix, strict=True)],
            )
            connection.commit()
    except sqlite3.Error as error:
        raise RuntimeError("Unable to create the dense retrieval index.") from error
    return {
        "engine": ENGINE,
        "engine_version": "0.1",
        "model_family": MODEL_FAMILY,
        "model_id": MODEL_ID,
        "model_revision": MODEL_REVISION,
        "query_instruction": INSTRUCTION,
        "pooling": POOLING,
        "model_sha256": artifact_digest,
        "vector_dimension": int(matrix.shape[1]),
        "vector_dtype": "float32",
        "index_sha256": _file_digest(database),
    }


def search_dense_index(
    clauses: list[dict[str, Any]], directory: Path, query: str, limit: int, model_dir: Path,
) -> tuple[list[dict[str, Any]], int]:
    """Verify local artifact and index identities, then rank candidates by cosine similarity."""
    import numpy as np

    manifest = load_json((directory / "manifest.json").read_text(encoding="utf-8"))
    model_path = model_dir.expanduser().resolve(strict=True)
    artifact_digest = _artifact_digest(str(model_path))
    database = directory / "dense.sqlite3"
    if manifest.get("model_sha256") != artifact_digest:
        raise ValueError("Embedding model artifact does not match the model used to build this index.")
    if manifest.get("index_sha256") != _file_digest(database):
        raise ValueError("Dense retrieval index fingerprint does not match its manifest.")
    model = _load_model(str(model_path))
    query_text = f"Instruct: {INSTRUCTION}\nQuery: {query}"
    try:
        vector = np.asarray(model.encode_query(
            query_text, show_progress_bar=False, convert_to_numpy=True, normalize_embeddings=True,
        ), dtype=np.float32).reshape(-1)
    except Exception as error:
        raise RuntimeError("Unable to encode the search query with the local embedding model.") from error
    if vector.size != manifest.get("vector_dimension") or not np.isfinite(vector).all():
        raise RuntimeError("Embedding model returned a query vector incompatible with the index.")

    by_id = {clause["clause_id"]: clause for clause in clauses}
    candidates: list[dict[str, Any]] = []
    try:
        connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = connection.execute("SELECT clause_id, vector FROM vectors ORDER BY clause_id").fetchall()
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise RuntimeError("Unable to read the dense retrieval index.") from error
    if len(rows) != len(clauses) or {row[0] for row in rows} != set(by_id):
        raise ValueError("Dense retrieval index clauses do not match the supplied snapshot.")
    ranked: list[tuple[float, str]] = []
    for clause_id, blob in rows:
        embedding = np.frombuffer(blob, dtype=np.float32)
        if embedding.size != vector.size or not np.isfinite(embedding).all():
            raise ValueError("Dense retrieval index contains an invalid vector.")
        ranked.append((float(np.dot(vector, embedding)), clause_id))
    ranked.sort(key=lambda item: (-round(item[0], 6), item[1]))
    for score, clause_id in ranked[:limit]:
        clause = by_id[clause_id]
        item = {"clause": clause["clause_id"], "document": clause["document_id"],
                "chars": clause["chars"], "text": clause["text"], "score": round(score, 6)}
        for optional in ("page", "source_path", "source_regions"):
            if optional in clause:
                item[optional] = clause[optional]
        candidates.append(item)
    return candidates, len(ranked)
