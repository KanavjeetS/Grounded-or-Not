import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app as cli
from grounded.ensemble_diagnostic import LocalNliService
from grounded.grounding_diagnostic import LocalGroundingService
from grounded.policy import compile_text_policies
from grounded.retrieval import build_index
from grounded.snapshot_review import review_snapshot


@pytest.fixture
def refunds():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    return compile_text_policies(base / "policies"), json.loads((base / "rules.json").read_text(encoding="utf-8"))


def test_exhaustive_review_contains_exceptions_and_exact_spans(refunds):
    snapshot, rules = refunds
    result = review_snapshot(snapshot, rules, "A refund is available.", action="receive_refund")
    assert result["answer_verdict"] == "NEEDS_REVIEW" and result["coverage_verified"] is False
    claim, = result["claims"]
    assert claim["verdict"] == "ABSTAIN" and claim["retrieval"]["method"] == "exhaustive"
    assert len(claim["evidence"]) == len(snapshot["clauses"])
    assert any("exception" in item["roles"] and "clearance" in item["text"].lower() for item in claim["evidence"])
    docs = {doc["document_id"]: doc["text"] for doc in snapshot["documents"]}
    assert all(docs[item["document"]][slice(*item["chars"])] == item["text"] for item in claim["evidence"])


def test_optional_model_context_maps_to_source(refunds, tmp_path):
    snapshot, rules = refunds

    class Support:
        def fits(self, evidence, claim):
            return True

        def score(self, evidence, claim):
            return 0.3

    class Nli:
        def score(self, evidence, claim):
            return {"entailment": 0.1, "neutral": 0.2, "contradiction": 0.7}

    support = LocalGroundingService(str(tmp_path), lambda _: Support())
    nli = LocalNliService(str(tmp_path), lambda _: Nli())
    result = review_snapshot(snapshot, rules, "Refunds are available.", include_models=True,
                             grounding_service=support, nli_service=nli)
    claim, = result["claims"]
    observation = claim["model_analysis"]
    assert observation["status"] == "scored" and observation["signals"]["verdict"] is None
    context = "\n\n".join(item["text"] for item in claim["evidence"])
    docs = {doc["document_id"]: doc["text"] for doc in snapshot["documents"]}
    for item in observation["context_map"]:
        assert context[slice(*item["context_chars"])] == docs[item["document"]][slice(*item["document_chars"])]


def test_large_snapshot_requires_index_and_uses_lexical_candidates(tmp_path):
    source = tmp_path / "policies"
    source.mkdir()
    (source / "policy.txt").write_text("\n\n".join(f"Clause {i}: " + ("zebraclauseref" if i == 100 else "ordinary") for i in range(201)), encoding="utf-8")
    snapshot = compile_text_policies(source)
    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    result = review_snapshot(snapshot, rules, "zebraclauseref")
    assert result["claims"][0]["retrieval_status"] == "requires_index"
    index = tmp_path / "index"
    build_index(snapshot, index)
    result = review_snapshot(snapshot, rules, "zebraclauseref", index_path=index)
    claim, = result["claims"]
    assert claim["retrieval"]["method"] == "qdrant-edge-bm25"
    assert claim["retrieval"]["candidate_count"] == 1 and "zebraclauseref" in claim["evidence"][0]["text"]
    result = review_snapshot(snapshot, rules, "ordinary", index_path=index, include_models=True,
                             grounding_service=object(), nli_service=object())
    assert result["claims"][0]["retrieval"]["candidate_truncated"] is True
    assert result["claims"][0]["model_analysis"]["status"] == "skipped"


def test_snapshot_review_api_and_cli_parity_and_integrity(refunds, tmp_path):
    snapshot, rules = refunds
    payload = {"snapshot": snapshot, "rules": rules, "answer": "Refunds are available.", "action": "receive_refund"}
    response = TestClient(api).post("/v1/snapshot-review", json=payload)
    assert response.status_code == 200
    paths = {}
    for key in ("snapshot", "rules"):
        paths[key] = tmp_path / f"{key}.json"
        paths[key].write_text(json.dumps(payload[key]), encoding="utf-8")
    paths["answer"] = tmp_path / "answer.txt"
    paths["answer"].write_bytes(payload["answer"].encode("utf-8"))
    result = CliRunner().invoke(cli, ["review-snapshot", "--snapshot", str(paths["snapshot"]), "--rules", str(paths["rules"]),
                                      "--answer", str(paths["answer"]), "--action", payload["action"]])
    assert result.exit_code == 30 and json.loads(result.stdout) == response.json()
    snapshot["documents"][0]["text"] = "tampered"
    assert TestClient(api).post("/v1/snapshot-review", json=payload).status_code == 422
