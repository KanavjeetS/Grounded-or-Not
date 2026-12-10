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


def test_snapshot_review_records_candidate_clause_and_rule_dependencies(refunds):
    snapshot, rules = refunds

    result = review_snapshot(snapshot, rules, "A refund is available.", action="receive_refund")

    dependencies, = result["dependencies"]["claims"]
    claim, = result["claims"]
    assert result["dependencies"]["method"] == "candidate_evidence_closure"
    assert result["dependencies"]["coverage_verified"] is False
    assert dependencies["claim_id"] == claim["claim_id"]
    assert dependencies["action"] == "receive_refund"
    assert dependencies["clauses"] == sorted(item["clause"] for item in claim["evidence"])
    assert dependencies["rules"] == sorted({rule for item in claim["evidence"] for rule in item["rules"]})
    assert dependencies["retrieval_complete"] is True
    assert dependencies["closure_complete"] is True
    assert dependencies["reference_links_verified"] is False
    assert dependencies["coverage_verified"] is False


def test_committed_refund_snapshot_matches_compiler_output(refunds):
    snapshot, _ = refunds
    fixture = Path(__file__).resolve().parents[1] / "examples/refunds/refund-snapshot.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == snapshot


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


def test_model_scoring_skips_unresolved_numbered_reference(tmp_path):
    (tmp_path / "policy.txt").write_text("1.1 Refunds are subject to Section 9.1.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    result = review_snapshot(snapshot, rules, "Refunds are allowed.", include_models=True,
                             grounding_service=object(), nli_service=object())
    claim = result["claims"][0]
    assert claim["reference_analysis"]["issues"][0]["status"] == "missing"
    assert claim["model_analysis"]["status"] == "skipped"
    assert claim["verdict"] == "ABSTAIN"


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


def test_structured_binding_connects_solver_to_evidence_without_assigning_verdict(refunds):
    snapshot, rules = refunds
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    answer = (base / "answer-30-days.txt").read_bytes().decode("utf-8")
    bindings = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))
    context = json.loads((base / "eligible-context.json").read_text(encoding="utf-8"))
    result = review_snapshot(snapshot, rules, answer, bindings=bindings, customer_context=context)
    claim, = result["claims"]
    assert claim["verdict"] == "ABSTAIN" and result["answer_verdict"] == "NEEDS_REVIEW"
    assert claim["structured_analysis"]["claim_binding_verified"] is False
    diagnostic = claim["structured_analysis"]["diagnostic"]
    assert diagnostic["diagnostic_verdict"] == "CONTRADICTED"
    assert diagnostic["coverage_verified"] is False and diagnostic["registry_review_verified"] is False
    assert 14 < diagnostic["conditioned_analysis"]["denied_example"]["facts"]["days_since_delivery"] <= 30
    assert any("exception" in item["roles"] for item in claim["evidence"])


def test_binding_must_match_exact_current_claim_and_selected_action(refunds):
    snapshot, rules = refunds
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    answer = (base / "answer-30-days.txt").read_bytes().decode("utf-8")
    bindings = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="exact matching text"):
        review_snapshot(snapshot, rules, answer.replace("30", "45"), bindings=bindings)
    with pytest.raises(ValueError, match="uniquely"):
        review_snapshot(snapshot, rules, answer, bindings=bindings * 2)
    wrong = [{**bindings[0], "claim_id": "c2"}]
    with pytest.raises(ValueError, match="uniquely"):
        review_snapshot(snapshot, rules, answer, bindings=wrong)
    modified_rules = json.loads(json.dumps(rules))
    modified_rules["rules"][1]["action"] = "other_action"
    with pytest.raises(ValueError, match="conflicts"):
        review_snapshot(snapshot, modified_rules, answer, action="other_action", bindings=bindings)


def test_structured_binding_api_cli_parity(refunds, tmp_path):
    snapshot, rules = refunds
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    answer_file, bindings_file, context_file = (base / name for name in ("answer-30-days.txt", "answer-30-bindings.json", "eligible-context.json"))
    payload = {"snapshot": snapshot, "rules": rules, "answer": answer_file.read_bytes().decode("utf-8"),
               "bindings": json.loads(bindings_file.read_text(encoding="utf-8")),
               "customer_context": json.loads(context_file.read_text(encoding="utf-8"))}
    response = TestClient(api).post("/v1/snapshot-review", json=payload)
    assert response.status_code == 200
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    result = CliRunner().invoke(cli, ["review-snapshot", "--snapshot", str(snapshot_file), "--rules", str(base / "rules.json"),
                                      "--answer", str(answer_file), "--bindings", str(bindings_file), "--context", str(context_file)])
    assert result.exit_code == 30 and json.loads(result.stdout) == response.json()


def test_clearance_counterexample_demo_matches_api_and_cli(refunds, tmp_path):
    snapshot, rules = refunds
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    answer_file = base / "answer-30-days.txt"
    bindings_file = base / "answer-30-bindings.json"
    context_file = base / "clearance-context.json"
    payload = {
        "snapshot": snapshot,
        "rules": rules,
        "answer": answer_file.read_bytes().decode("utf-8"),
        "action": "receive_refund",
        "bindings": json.loads(bindings_file.read_text(encoding="utf-8")),
        "customer_context": json.loads(context_file.read_text(encoding="utf-8")),
    }

    response = TestClient(api).post("/v1/snapshot-review", json=payload)
    assert response.status_code == 200
    snapshot_file = tmp_path / "snapshot.json"
    rules_file = tmp_path / "rules.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    result = CliRunner().invoke(cli, [
        "review-snapshot", "--snapshot", str(snapshot_file), "--rules", str(rules_file),
        "--answer", str(answer_file), "--action", "receive_refund", "--bindings", str(bindings_file),
        "--context", str(context_file),
    ])

    assert result.exit_code == 30 and json.loads(result.stdout) == response.json()
    report = response.json()
    claim, = report["claims"]
    assert report["answer_verdict"] == "NEEDS_REVIEW"
    assert claim["structured_analysis"]["diagnostic"]["diagnostic_verdict"] == "CONTRADICTED"
    denied = claim["structured_analysis"]["diagnostic"]["conditioned_analysis"]["denied_example"]
    assert denied["facts"]["item.category"] == "clearance"
    assert "refunds/R-4.3" in denied["blocking_exceptions"]
    assert any("not refundable" in evidence["text"] for evidence in claim["evidence"])
