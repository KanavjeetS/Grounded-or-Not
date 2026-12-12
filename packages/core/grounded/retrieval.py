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
from grounded.retrieval_reranker import rerank_candidates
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
    if engine not in ("qdrant-edge", "sqlite", "qwen3-dense", "hybrid"):
        raise ValueError("Index engine must be 'qdrant-edge', 'sqlite', 'qwen3-dense', or 'hybrid'.")
    clauses = _clauses(snapshot)
    if engine in ("qwen3-dense", "hybrid"):
        if embedding_model_dir is None:
            raise ValueError("Dense retrieval requires --model-dir with the pinned local Qwen3 artifact.")
        if engine == "hybrid":
            if not clauses:
                raise ValueError("Hybrid retrieval requires at least one policy clause.")
            directory.mkdir()
            lexical_meta = build_sqlite_index(clauses, directory / "lexical")
            dense_meta = build_dense_index(clauses, directory / "dense", embedding_model_dir)
            dense_manifest = {"index_version": INDEX_VERSION, "snapshot_id": snapshot["snapshot_id"],
                              "clause_count": len(clauses), **dense_meta}
            with (directory / "dense" / "manifest.json").open("x", encoding="utf-8", newline="\n") as file:
                json.dump(dense_manifest, file, indent=2, sort_keys=True)
                file.write("\n")
            hybrid_manifest = {
                "index_version": INDEX_VERSION, "snapshot_id": snapshot["snapshot_id"],
                "clause_count": len(clauses), "engine": "hybrid-rrf", "engine_version": "0.1",
                "lexical_engine": "sqlite-fts5-bm25", "lexical_engine_version": lexical_meta["engine_version"],
                "lexical_index_sha256": lexical_meta["index_sha256"],
                "dense_engine": DENSE_ENGINE, "model_family": dense_meta["model_family"],
                "model_id": dense_meta["model_id"], "model_revision": dense_meta["model_revision"],
                "query_instruction": dense_meta["query_instruction"], "pooling": dense_meta["pooling"],
                "model_sha256": dense_meta["model_sha256"], "vector_dimension": dense_meta["vector_dimension"],
                "vector_dtype": dense_meta["vector_dtype"], "dense_index_sha256": dense_meta["index_sha256"],
                "rrf_constant": 60,
            }
            with (directory / "manifest.json").open("x", encoding="utf-8", newline="\n") as file:
                json.dump(hybrid_manifest, file, indent=2, sort_keys=True)
                file.write("\n")
            return hybrid_manifest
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
    embedding_model_dir: Path | None = None, reranker_model_dir: Path | None = None,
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
    retrieval_provenance: dict[str, Any] | None = None
    candidate_limit = min(len(clauses), max(limit, 100)) if reranker_model_dir is not None else limit
    engine_name = manifest.get("engine") if isinstance(manifest, dict) else None
    if engine_name == "hybrid-rrf":
        if embedding_model_dir is None:
            raise ValueError("This hybrid index requires the same local embedding model artifact used to build it.")
        expected_fields = {
            "index_version", "snapshot_id", "clause_count", "engine", "engine_version", "lexical_engine",
            "lexical_engine_version", "lexical_index_sha256", "dense_engine", "model_family", "model_id",
            "model_revision", "query_instruction", "pooling", "model_sha256", "vector_dimension",
            "vector_dtype", "dense_index_sha256", "rrf_constant",
        }
        if (not isinstance(manifest, dict) or set(manifest) != expected_fields
                or manifest.get("index_version") != INDEX_VERSION
                or manifest.get("snapshot_id") != snapshot["snapshot_id"]
                or manifest.get("clause_count") != len(clauses)
                or manifest.get("engine_version") != "0.1"
                or manifest.get("lexical_engine") != "sqlite-fts5-bm25"
                or manifest.get("lexical_engine_version") != SQLITE_INDEX_VERSION
                or manifest.get("lexical_index_sha256") != hashlib.sha256(
                    ((directory / "lexical") / "index.sqlite3").read_bytes()).hexdigest()
                or manifest.get("dense_engine") != DENSE_ENGINE
                or manifest.get("model_family") != MODEL_FAMILY
                or manifest.get("model_id") != MODEL_ID
                or manifest.get("model_revision") != MODEL_REVISION
                or manifest.get("query_instruction") != INSTRUCTION
                or manifest.get("pooling") != POOLING
                or manifest.get("vector_dtype") != "float32"
                or manifest.get("rrf_constant") != 60):
            raise ValueError("Hybrid index manifest does not match the snapshot or required engines.")
        dense_manifest = load_json(((directory / "dense") / "manifest.json").read_text(encoding="utf-8"))
        if (not isinstance(dense_manifest, dict)
                or dense_manifest.get("snapshot_id") != snapshot["snapshot_id"]
                or dense_manifest.get("clause_count") != len(clauses)
                or dense_manifest.get("engine") != DENSE_ENGINE
                or dense_manifest.get("engine_version") != "0.1"
                or dense_manifest.get("model_family") != manifest.get("model_family")
                or dense_manifest.get("model_sha256") != manifest.get("model_sha256")
                or dense_manifest.get("model_id") != manifest.get("model_id")
                or dense_manifest.get("model_revision") != manifest.get("model_revision")
                or dense_manifest.get("query_instruction") != manifest.get("query_instruction")
                or dense_manifest.get("pooling") != manifest.get("pooling")
                or dense_manifest.get("vector_dimension") != manifest.get("vector_dimension")
                or dense_manifest.get("vector_dtype") != manifest.get("vector_dtype")
                or dense_manifest.get("index_sha256") != manifest.get("dense_index_sha256")):
            raise ValueError("Hybrid dense index manifest does not match the combined index.")
        retrieval_provenance = {
            "model_id": manifest["model_id"], "model_revision": manifest["model_revision"],
            "model_sha256": manifest["model_sha256"], "dense_index_sha256": manifest["dense_index_sha256"],
            "query_instruction": manifest["query_instruction"], "pooling": manifest["pooling"],
            "lexical_engine": manifest["lexical_engine"],
            "lexical_engine_version": manifest["lexical_engine_version"],
            "lexical_index_sha256": manifest["lexical_index_sha256"],
            "fusion": "reciprocal-rank-fusion", "rrf_constant": manifest["rrf_constant"],
        }
        lexical_limit = min(len(clauses), max(limit, 1000))
        lexical_candidates, _ = search_sqlite_index(directory / "lexical", clauses, query, lexical_limit)
        dense_candidates, _ = search_dense_index(clauses, directory / "dense", query, lexical_limit, embedding_model_dir)
        lexical_by_id = {item["clause"]: item for item in lexical_candidates}
        dense_by_id = {item["clause"]: item for item in dense_candidates}
        fusion_scores: dict[str, float] = {}
        for rank, clause_id in enumerate(lexical_by_id, start=1):
            fusion_scores[clause_id] = fusion_scores.get(clause_id, 0.0) + 1 / (60 + rank)
        for rank, clause_id in enumerate(dense_by_id, start=1):
            fusion_scores[clause_id] = fusion_scores.get(clause_id, 0.0) + 1 / (60 + rank)
        by_id = {clause["clause_id"]: clause for clause in clauses}
        fused = sorted(fusion_scores.items(), key=lambda item: (-round(item[1], 9), item[0]))
        for clause_id, score in fused[:max(candidate_limit, 1)]:
            clause = by_id[clause_id]
            item: dict[str, Any] = {
                "clause": clause_id, "document": clause["document_id"], "chars": clause["chars"],
                "text": clause["text"], "score": round(score, 9),
                "retrieval_sources": [name for name, rows in (("bm25", lexical_by_id), ("dense", dense_by_id))
                                      if clause_id in rows],
                "component_scores": {
                    name: rows[clause_id]["score"] for name, rows in (("bm25", lexical_by_id), ("dense", dense_by_id))
                    if clause_id in rows
                },
            }
            for optional in ("page", "source_path", "source_regions"):
                if optional in clause:
                    item[optional] = clause[optional]
            candidates.append(item)
        match_count = len(clauses)
        retrieval_name = "hybrid-rrf"
    elif engine_name == DENSE_ENGINE:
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
        candidates, match_count = search_dense_index(clauses, directory, query, candidate_limit, embedding_model_dir)
        retrieval_name = DENSE_ENGINE
        retrieval_provenance = {
            "model_id": manifest["model_id"], "model_revision": manifest["model_revision"],
            "model_sha256": manifest["model_sha256"], "dense_index_sha256": manifest["index_sha256"],
            "query_instruction": manifest["query_instruction"], "pooling": manifest["pooling"],
        }
    elif engine_name == "sqlite-fts5-bm25":
        index_digest = hashlib.sha256((directory / "index.sqlite3").read_bytes()).hexdigest()
        expected = {**common, "engine": "sqlite-fts5-bm25", "engine_version": SQLITE_INDEX_VERSION,
                    "index_sha256": index_digest}
        if manifest != expected:
            raise ValueError("Index manifest does not match the snapshot or required engine version.")
        candidates, match_count = search_sqlite_index(directory, clauses, query, candidate_limit)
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
                    for match in ranked[:candidate_limit]:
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
    if reranker_model_dir is not None:
        rerank_pool, remaining_candidates = candidates[:100], candidates[100:]
        reranked_candidates, reranker_provenance = rerank_candidates(query, rerank_pool, reranker_model_dir)
        candidates = [*reranked_candidates, *remaining_candidates]
        if retrieval_provenance is None:
            retrieval_provenance = {}
        retrieval_provenance["reranker"] = reranker_provenance
        candidates = candidates[:limit]
    result: dict[str, Any] = {"schema_version": "0.1", "snapshot_id": snapshot["snapshot_id"],
              "snapshot_status": snapshot["status"], "retrieval": retrieval_name,
              "match_count": match_count, "candidate_truncated": match_count > limit,
              "candidates": candidates}
    if retrieval_provenance is not None:
        result["retrieval_provenance"] = retrieval_provenance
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
