from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

import pytest
from qdrant_edge import EdgeShard, Point, TextIndexParams, UpdateOperation
from typer.testing import CliRunner

from grounded.cli import app
from grounded.policy import compile_text_policies
from grounded.retrieval import build_index, search_index
from grounded.retrieval_sqlite import SQLITE_INDEX_VERSION


@pytest.fixture
def indexed_refunds(tmp_path):
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    index = tmp_path / "index"
    build_index(snapshot, index)
    return snapshot, rules, index


def test_search_returns_source_spans_and_closes_over_exceptions(indexed_refunds):
    snapshot, rules, index = indexed_refunds
    result = search_index(snapshot, index, "unused packaging", rule_set=rules)
    assert result["match_count"] == 1
    assert result["candidate_truncated"] is False
    candidate, = result["candidates"]
    assert snapshot["documents"][0]["text"][slice(*candidate["chars"])] == candidate["text"]
    assert any("exception" in item["roles"] and "clearance" in item["text"].lower()
               for item in result["closure"]["evidence"])
    assert search_index(snapshot, index, "unmatchedxyz")["candidates"] == []


def test_sqlite_index_search_is_snapshot_bound_and_has_stable_scores(tmp_path):
    source = tmp_path / "policies"
    source.mkdir()
    (source / "a.txt").write_text("Refunds require an item.", encoding="utf-8")
    (source / "b.txt").write_text("Refunds require an item.", encoding="utf-8")
    snapshot = compile_text_policies(source)
    index = tmp_path / "sqlite-index"
    manifest = build_index(snapshot, index, "sqlite")

    assert manifest["engine"] == "sqlite-fts5-bm25"
    assert manifest["engine_version"] == SQLITE_INDEX_VERSION
    assert len(manifest["index_sha256"]) == 64
    result = search_index(snapshot, index, "REFUNDS")
    assert result["retrieval"] == "sqlite-fts5-bm25"
    assert result["match_count"] == 2
    assert [item["clause"] for item in result["candidates"]] == sorted(
        item["clause_id"] for item in snapshot["clauses"]
    )
    assert result["candidates"][0]["score"] > 0
    assert search_index(snapshot, index, "***")["match_count"] == 0

    database = index / "index.sqlite3"
    database.write_bytes(database.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="manifest"):
        search_index(snapshot, index, "refunds")


def test_sqlite_index_cli_selects_backend(tmp_path):
    source = tmp_path / "policies"
    source.mkdir()
    (source / "policy.txt").write_text("Refunds require an item.", encoding="utf-8")
    snapshot = compile_text_policies(source)
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    index = tmp_path / "cli-sqlite-index"
    result = CliRunner().invoke(app, ["index", str(snapshot_file), "--out", str(index), "--engine", "sqlite"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["engine"] == "sqlite-fts5-bm25"
    assert CliRunner().invoke(app, ["index", str(snapshot_file), "--out", str(tmp_path / "invalid"),
                                    "--engine", "unknown"]).exit_code == 2


def test_search_rejects_mismatched_snapshot_and_mutated_index(indexed_refunds, tmp_path):
    snapshot, rules, index = indexed_refunds
    other = tmp_path / "other"
    other.mkdir()
    (other / "policy.txt").write_text("Another policy", encoding="utf-8")
    with pytest.raises(ValueError, match="manifest"):
        search_index(compile_text_policies(other), index, "policy")
    shard = EdgeShard.load(str(index / "shard"))
    try:
        shard.update(UpdateOperation.upsert_points([Point(1, {"placeholder": [1.0]}, {"clause": "fake", "text": "fake"})]))
        shard.flush()
    finally:
        shard.close()
    with pytest.raises(ValueError, match="content"):
        search_index(snapshot, index, "unused", rule_set=rules)


def test_search_rejects_duplicate_keys_in_index_manifest(indexed_refunds):
    snapshot, _, index = indexed_refunds
    (index / "manifest.json").write_text('{"index_version":"1","index_version":"1"}', encoding="utf-8")

    with pytest.raises(ValueError, match="Duplicate JSON object key: 'index_version'"):
        search_index(snapshot, index, "unused")


def test_search_rejects_text_index_with_different_configuration(indexed_refunds):
    snapshot, _, index = indexed_refunds
    shard = EdgeShard.load(str(index / "shard"))
    try:
        shard.update(UpdateOperation.delete_field_index("text"))
        shard.update(UpdateOperation.create_field_index("text", TextIndexParams(scoring=True, lowercase=False)))
        shard.flush()
    finally:
        shard.close()
    with pytest.raises(ValueError, match="configuration"):
        search_index(snapshot, index, "unused")


def test_ranking_ties_are_stable_and_limit_is_explicit(tmp_path):
    source = tmp_path / "policies"
    source.mkdir()
    (source / "a.txt").write_text("Refunds require an item.", encoding="utf-8")
    (source / "b.txt").write_text("Refunds require an item.", encoding="utf-8")
    snapshot = compile_text_policies(source)
    index = tmp_path / "index"
    build_index(snapshot, index)
    with pytest.raises(FileExistsError):
        build_index(snapshot, index)
    result = search_index(snapshot, index, "refunds", limit=1)
    assert result["match_count"] == 2
    assert result["candidate_truncated"] is True
    assert result["candidates"][0]["clause"] == min(clause["clause_id"] for clause in snapshot["clauses"])


def test_punctuation_only_clause_does_not_invalidate_index(tmp_path):
    source = tmp_path / "policies"
    source.mkdir()
    (source / "policy.txt").write_text("Refunds are permitted.\n\n---", encoding="utf-8")
    snapshot = compile_text_policies(source)
    index = tmp_path / "index"
    build_index(snapshot, index)
    assert search_index(snapshot, index, "REFUNDS")["match_count"] == 1


def test_concurrent_searches_across_processes_are_serialized(indexed_refunds, tmp_path):
    snapshot, _, index = indexed_refunds
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    code = ("import json,sys; from pathlib import Path; from grounded.retrieval import search_index; "
            "s=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')); "
            "print(json.dumps(search_index(s,Path(sys.argv[2]),'unused'))) ")
    def run_search(_):
        return subprocess.run([sys.executable, "-c", code, str(snapshot_file), str(index)],
                              capture_output=True, text=True, timeout=60, check=True).stdout
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_search, range(4)))
    assert all(json.loads(result)["match_count"] == 1 for result in results)
    assert len(set(results)) == 1


def test_index_and_search_cli(indexed_refunds, tmp_path):
    snapshot, rules, _ = indexed_refunds
    snapshot_file = tmp_path / "snapshot.json"
    rules_file = tmp_path / "rules.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    index = tmp_path / "cli-index"
    runner = CliRunner()
    assert runner.invoke(app, ["index", str(snapshot_file), "--out", str(index)]).exit_code == 0
    result = runner.invoke(app, ["search", "--snapshot", str(snapshot_file), "--index", str(index),
                                 "--query", "unused", "--rules", str(rules_file)])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["closure"]["evidence"]) == 2


@pytest.mark.parametrize(("mutation", "expected_error"), [
    ("missing_version", "schema_version"),
    ("unknown_dataset_field", "Additional properties are not allowed"),
    ("missing_query_id", "'id' is a required property"),
    ("duplicate_query_id", "query IDs must be unique"),
    ("duplicate_relevant_clause", "non-unique elements"),
    ("unknown_clause_id", "references clause IDs absent from the snapshot"),
])
def test_eval_retrieval_cli_rejects_malformed_label_datasets(indexed_refunds, tmp_path, mutation, expected_error):
    snapshot, _, _ = indexed_refunds
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    dataset = {
        "schema_version": "0.1",
        "name": "retrieval-labels",
        "queries": [{
            "id": "query-1",
            "query": "refund deadline",
            "relevant_clause_ids": [snapshot["clauses"][0]["clause_id"]],
        }],
    }
    if mutation == "missing_version":
        del dataset["schema_version"]
    elif mutation == "unknown_dataset_field":
        dataset["unexpected"] = True
    elif mutation == "missing_query_id":
        del dataset["queries"][0]["id"]
    elif mutation == "duplicate_query_id":
        dataset["queries"].append({**dataset["queries"][0]})
    elif mutation == "duplicate_relevant_clause":
        dataset["queries"][0]["relevant_clause_ids"].append(snapshot["clauses"][0]["clause_id"])
    elif mutation == "unknown_clause_id":
        dataset["queries"][0]["relevant_clause_ids"] = ["clause-does-not-exist"]
    else:
        raise AssertionError(f"Unhandled mutation: {mutation}")

    dataset_file = tmp_path / "retrieval-labels.json"
    dataset_file.write_text(json.dumps(dataset), encoding="utf-8")
    index = tmp_path / "empty-index"
    index.mkdir()
    result = CliRunner().invoke(app, [
        "eval-retrieval", str(snapshot_file), "--dataset", str(dataset_file), "--index-dir", str(index),
    ])

    assert result.exit_code == 2
    assert expected_error in result.stderr
    assert "Traceback" not in result.stderr
