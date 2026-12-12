"""Snapshot-bound local BM25 candidate retrieval using Qdrant Edge.

Indexes are explicitly created in a caller-selected directory and contain policy
text. Search checks each indexed point against the supplied draft snapshot.
"""

from importlib.metadata import version
import hashlib
import json
from pathlib import Path
from typing import Any, cast

from filelock import FileLock, Timeout
from qdrant_edge import (
    Distance, EdgeConfig, EdgeShard, EdgeVectorParams, Point, QueryRequest,
    PayloadSchemaType, TextIndexParams, TextQuery, TextScoringType, TokenizerType, UpdateOperation,
)

from grounded.evidence import close_evidence
from grounded.policy import validate_draft_snapshot
from grounded.retrieval_sqlite import build_sqlite_index, search_sqlite_index, SQLITE_INDEX_VERSION
from grounded.retrieval_dense import (
    build_dense_index, search_dense_index, ENGINE as DENSE_ENGINE, MODEL_FAMILY, MODEL_ID,
    MODEL_REVISION, INSTRUCTION, POOLING,
)
from grounded.serialization import load_json


INDEX_VERSION = "0.1"
EDGE_VERSION = "0.9.0"


def _clauses(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(snapshot["clauses"], key=lambda clause: clause["clause_id"])


def build_index(
    snapshot: dict[str, Any], directory: Path, engine: str = "qdrant-edge", embedding_model_dir: Path | None = None,
) -> dict[str, Any]:
    """Create a new local index; an existing destination is never replaced."""
    validate_draft_snapshot(snapshot)
    if engine not in ("qdrant-edge", "sqlite", "qwen3-dense"):
        raise ValueError("Index engine must be 'qdrant-edge', 'sqlite', or 'qwen3-dense'.")
    clauses = _clauses(snapshot)
    if engine == "qwen3-dense":
        if embedding_model_dir is None:
            raise ValueError("The qwen3-dense engine requires --model-dir with a local model artifact.")
        dense_meta = build_dense_index(clauses, directory, embedding_model_dir)
        dense_manifest = {"index_version": INDEX_VERSION, "snapshot_id": snapshot["snapshot_id"],
                          "clause_count": len(clauses), **dense_meta}
        with (directory / "manifest.json").open("x", encoding="utf-8", newline="\n") as file:
            json.dump(dense_manifest, file, indent=2, sort_keys=True)
            file.write("\n")
        return dense_manifest
    if engine == "sqlite":
        sqlite_meta = build_sqlite_index(clauses, directory)
        manifest: dict[str, Any] = {"index_version": INDEX_VERSION, "engine": "sqlite-fts5-bm25",
                    "engine_version": sqlite_meta["engine_version"], "snapshot_id": snapshot["snapshot_id"],
                    "clause_count": len(clauses), "index_sha256": sqlite_meta["index_sha256"]}
        with (directory / "manifest.json").open("x", encoding="utf-8", newline="\n") as file:
            json.dump(manifest, file, indent=2, sort_keys=True)
            file.write("\n")
        return manifest
    if version("qdrant-edge-py") != EDGE_VERSION:
        raise RuntimeError(f"Qdrant Edge {EDGE_VERSION} is required to build this index.")
    directory.mkdir()
    config = EdgeConfig(vectors={"placeholder": EdgeVectorParams(size=1, distance=Distance.Cosine)})
    try:
        shard = EdgeShard.create(str(directory / "shard"), config)
    except Exception as error:
        raise RuntimeError("Unable to create the Qdrant index.") from error
    try:
        try:
            shard.update(UpdateOperation.create_field_index("text", TextIndexParams(scoring=True, lowercase=True)))
            points = [Point(index, {"placeholder": [1.0]}, {"clause": clause["clause_id"], "text": clause["text"]})
                      for index, clause in enumerate(clauses, start=1)]
            shard.update(UpdateOperation.upsert_points(points))
            shard.flush()
        except Exception as error:
            raise RuntimeError("Unable to populate the Qdrant index.") from error
    finally:
        shard.close()
    manifest = {"index_version": INDEX_VERSION, "engine": "qdrant-edge-bm25", "engine_version": EDGE_VERSION,
                "snapshot_id": snapshot["snapshot_id"], "clause_count": len(clauses)}
    with (directory / "manifest.json").open("x", encoding="utf-8", newline="\n") as file:
        json.dump(manifest, file, indent=2, sort_keys=True)
        file.write("\n")
    return manifest


def search_index(
    snapshot: dict[str, Any], directory: Path, query: str, limit: int = 50,
    rule_set: dict[str, Any] | None = None, action: str | None = None,
    embedding_model_dir: Path | None = None,
) -> dict[str, Any]:
    """Find lexical candidates and optionally close over proposed rule links."""
    validate_draft_snapshot(snapshot)
    if not query.strip():
        raise ValueError("Search query must not be empty.")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Search limit must be between 1 and 1000.")
    manifest = load_json((directory / "manifest.json").read_text(encoding="utf-8"))
    clauses = _clauses(snapshot)
    common = {"index_version": INDEX_VERSION, "snapshot_id": snapshot["snapshot_id"],
              "clause_count": len(clauses)}
    candidates: list[dict[str, Any]] = []
    engine_name = manifest.get("engine") if isinstance(manifest, dict) else None
    if engine_name == DENSE_ENGINE:
        if embedding_model_dir is None:
            raise ValueError("This dense index requires the same local embedding model artifact used to build it.")
        expected_fields = {"index_version", "snapshot_id", "clause_count", "engine", "engine_version",
                           "model_family", "model_id", "model_revision", "query_instruction", "pooling",
                           "model_sha256", "vector_dimension", "vector_dtype", "index_sha256"}
        if (set(manifest) != expected_fields or manifest.get("index_version") != INDEX_VERSION
                or manifest.get("snapshot_id") != snapshot["snapshot_id"]
                or manifest.get("clause_count") != len(clauses)
                or manifest.get("engine_version") != "0.1"
                or manifest.get("model_family") != MODEL_FAMILY
                or manifest.get("model_id") != MODEL_ID
                or manifest.get("model_revision") != MODEL_REVISION
                or manifest.get("query_instruction") != INSTRUCTION
                or manifest.get("pooling") != POOLING
                or manifest.get("vector_dtype") != "float32"):
            raise ValueError("Dense index manifest does not match the snapshot or required engine version.")
        candidates, match_count = search_dense_index(clauses, directory, query, limit, embedding_model_dir)
        retrieval_name = DENSE_ENGINE
    elif engine_name == "sqlite-fts5-bm25":
        index_digest = hashlib.sha256((directory / "index.sqlite3").read_bytes()).hexdigest()
        expected = {**common, "engine": "sqlite-fts5-bm25", "engine_version": SQLITE_INDEX_VERSION,
                    "index_sha256": index_digest}
        if manifest != expected:
            raise ValueError("Index manifest does not match the snapshot or required engine version.")
        candidates, match_count = search_sqlite_index(directory, clauses, query, limit)
        retrieval_name = "sqlite-fts5-bm25"
    elif engine_name == "qdrant-edge-bm25":
        expected = {**common, "engine": "qdrant-edge-bm25", "engine_version": EDGE_VERSION}
        if manifest != expected or version("qdrant-edge-py") != EDGE_VERSION:
            raise ValueError("Index manifest does not match the snapshot or required engine version.")
        match_count = 0
        retrieval_name = "qdrant-edge-bm25"
    else:
        raise ValueError("Index manifest does not match the snapshot or required engine version.")
    if retrieval_name == "qdrant-edge-bm25":
        try:
            with FileLock(str(directory / ".grounded-search.lock"), timeout=30):
                try:
                    shard = EdgeShard.load(str(directory / "shard"))
                except Exception as error:
                    raise RuntimeError("Unable to open the Qdrant index.") from error
                try:
                    info = shard.info()
                    if info.points_count != len(clauses):
                        raise ValueError("Index point count does not match the snapshot.")
                    text_index = info.payload_schema.get("text")
                    params = text_index.params if text_index else None
                    if (not text_index or text_index.data_type != PayloadSchemaType.Text or
                        not isinstance(params, TextIndexParams) or
                        params.tokenizer != TokenizerType.Word or params.lowercase is not True or
                        params.scoring is None or params.scoring.type != TextScoringType.Bm25 or
                        any(getattr(params, field) is not None for field in
                            ("min_token_len", "max_token_len", "ascii_folding", "stopwords", "stemmer", "nested")) or
                        text_index.points > len(clauses)):
                        raise ValueError("Index text configuration does not match the required BM25 settings.")
                    records = shard.retrieve(list(range(1, len(clauses) + 1)), with_payload=True, with_vector=False)
                    payloads = {record.id: record.payload for record in records}
                    for index, clause in enumerate(clauses, start=1):
                        if payloads.get(index) != {"clause": clause["clause_id"], "text": clause["text"]}:
                            raise ValueError("Index content does not match the snapshot.")
                    # Fetch every lexical match before truncating so ties are resolved
                    # by clause ID instead of the index's internal ordering.
                    matches = shard.query(QueryRequest(query=TextQuery("text", query), limit=len(clauses), with_payload=True))
                    for point in matches:
                        if not isinstance(point.payload, dict) or not isinstance(point.payload.get("clause"), str):
                            raise ValueError("Index search returned an invalid clause payload.")
                    ranked = sorted(
                        matches,
                        key=lambda point: (
                            -round(float(point.score), 6), cast(dict[str, Any], point.payload)["clause"]
                        ),
                    )
                    by_id = {clause["clause_id"]: clause for clause in clauses}
                    for match in ranked[:limit]:
                        if not isinstance(match.payload, dict):
                            raise ValueError("Index search returned an invalid clause payload.")
                        clause = by_id[match.payload["clause"]]
                        candidates.append({"clause": clause["clause_id"], "document": clause["document_id"],
                                           "chars": clause["chars"], "text": clause["text"],
                                           "score": round(float(match.score), 6)})
                        if "page" in clause:
                            candidates[-1]["page"] = clause["page"]
                        if "source_path" in clause:
                            candidates[-1]["source_path"] = clause["source_path"]
                        if "source_regions" in clause:
                            candidates[-1]["source_regions"] = clause["source_regions"]
                    match_count = len(ranked)
                except ValueError:
                    raise
                except Exception as error:
                    raise RuntimeError("Unable to query the Qdrant index.") from error
                finally:
                    shard.close()
        except Timeout as error:
            raise RuntimeError("Timed out waiting for the local index lock.") from error
    result: dict[str, Any] = {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"],
              "snapshot_status": snapshot["status"], "retrieval": retrieval_name,
              "match_count": match_count, "candidate_truncated": match_count > limit,
              "candidates": candidates}
    if rule_set is not None:
        seeds = [item["clause"] for item in candidates]
        if seeds or action:
            result["closure"] = close_evidence(snapshot, rule_set, seeds, action)
        else:
            # Still validate rules even if no lexical candidates were returned.
            from grounded.policy import validate_rules
            errors = validate_rules(rule_set, snapshot)
            if errors:
                raise ValueError("Invalid rule set: " + " ".join(errors))
            result["closure"] = {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"],
                                 "snapshot_status": snapshot["status"], "max_depth": 2,
                                 "truncated": False, "reference_analysis": {"method": "explicit_numbered_and_quoted_definition_same_document",
                                 "verified": False, "links": [], "issues": []}, "evidence": []}
    elif action:
        raise ValueError("An action requires a proposed rule set for evidence closure.")
    return result
