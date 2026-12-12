"""Evaluate ranked clause retrieval against explicit relevant-clause labels."""

from hashlib import sha256
import math
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
import rfc8785

from grounded.retrieval import search_index


RETRIEVAL_EVALUATION_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "name", "queries"],
    "additionalProperties": False,
    "properties": {
        "schema_version": {"const": "0.1"},
        "name": {"type": "string", "minLength": 1, "maxLength": 200},
        "queries": {
            "type": "array",
            "minItems": 1,
            "maxItems": 10_000,
            "items": {
                "type": "object",
                "required": ["id", "query", "relevant_clause_ids"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]*$"},
                    "query": {"type": "string", "minLength": 1, "maxLength": 10_000, "pattern": r"\S"},
                    "relevant_clause_ids": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 1_000,
                        "uniqueItems": True,
                        "items": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    },
                },
            },
        },
    },
}


def _ranking_metrics(retrieved: list[str], relevant: set[str], k: int) -> dict[str, float | int]:
    top_k = retrieved[:k]
    relevant_ranks = [rank for rank, clause_id in enumerate(top_k, start=1) if clause_id in relevant]
    dcg = sum(1 / math.log2(rank + 1) for rank in relevant_ranks)
    ideal_count = min(len(relevant), k)
    idcg = sum(1 / math.log2(rank + 1) for rank in range(1, ideal_count + 1))
    return {
        "relevant_retrieved": len(relevant_ranks),
        "recall": len(relevant_ranks) / len(relevant),
        "hit": int(bool(relevant_ranks)),
        "mrr": 1 / relevant_ranks[0] if relevant_ranks else 0.0,
        "ndcg": dcg / idcg if idcg else 0.0,
    }


def evaluate_retrieval(
    snapshot: dict[str, Any],
    index_directory: Path,
    dataset: object,
    ks: list[int] | tuple[int, ...] = (5, 10, 20),
    embedding_model_dir: Path | None = None,
    reranker_model_dir: Path | None = None,
) -> dict[str, Any]:
    """Measure clause recall and ranking quality without assigning answer verdicts."""
    errors = list(Draft202012Validator(RETRIEVAL_EVALUATION_SCHEMA).iter_errors(dataset))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid retrieval evaluation dataset at {location}: {error.message}")
    if not isinstance(dataset, dict):
        raise ValueError("Retrieval evaluation dataset must be a JSON object.")
    if (not isinstance(ks, (list, tuple)) or not ks or any(type(k) is not int or not 1 <= k <= 1000 for k in ks)
            or len(set(ks)) != len(ks)):
        raise ValueError("Retrieval evaluation cutoffs must be unique integers from 1 to 1000.")

    queries = dataset["queries"]
    query_ids = [item["id"] for item in queries]
    if len(query_ids) != len(set(query_ids)):
        raise ValueError("Retrieval evaluation query IDs must be unique.")
    clause_ids = {clause["clause_id"] for clause in snapshot.get("clauses", [])}
    for item in queries:
        unknown = set(item["relevant_clause_ids"]) - clause_ids
        if unknown:
            raise ValueError(f"Query {item['id']} references clause IDs absent from the snapshot.")

    cutoffs = sorted(ks)
    maximum_k = cutoffs[-1]
    query_rows: list[dict[str, Any]] = []
    accumulators = {
        k: {"recall": 0.0, "hit": 0, "mrr": 0.0, "ndcg": 0.0}
        for k in cutoffs
    }
    engine: str | None = None
    retrieval_provenance: dict[str, Any] | None = None
    for item in queries:
        result = search_index(snapshot, index_directory, item["query"], limit=maximum_k,
                              embedding_model_dir=embedding_model_dir,
                              reranker_model_dir=reranker_model_dir)
        if engine is None:
            engine = result["retrieval"]
            retrieval_provenance = result.get("retrieval_provenance")
        elif result["retrieval"] != engine:
            raise RuntimeError("Retrieval engine changed during one evaluation run.")
        elif result.get("retrieval_provenance") != retrieval_provenance:
            raise RuntimeError("Retrieval provenance changed during one evaluation run.")
        ranked_ids = [candidate["clause"] for candidate in result["candidates"]]
        relevant = set(item["relevant_clause_ids"])
        measured: dict[str, dict[str, float | int]] = {}
        for k in cutoffs:
            values = _ranking_metrics(ranked_ids, relevant, k)
            measured[str(k)] = values
            for metric in accumulators[k]:
                accumulators[k][metric] += float(values[metric])
        query_rows.append({"id": item["id"], "retrieved_clause_ids": ranked_ids, "metrics_at_k": measured})

    query_count = len(queries)
    metrics_at_k = {
        str(k): {
            f"mean_{metric}" if metric != "hit" else "hit_rate": value / query_count
            for metric, value in accumulators[k].items()
        }
        for k in cutoffs
    }
    try:
        dataset_digest = "sha256:" + sha256(rfc8785.dumps(dataset)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Retrieval evaluation dataset cannot be represented as canonical JSON.") from error
    response = {
        "schema_version": "0.1",
        "dataset_name": dataset["name"],
        "dataset_sha256": dataset_digest,
        "snapshot_id": snapshot["snapshot_id"],
        "retrieval": engine,
        "query_count": query_count,
        "relevant_clause_assignments": sum(len(item["relevant_clause_ids"]) for item in queries),
        "metrics_at_k": metrics_at_k,
        "queries": query_rows,
        "verdicts_assigned": False,
    }
    if retrieval_provenance is not None:
        response["retrieval_provenance"] = retrieval_provenance
    return response
