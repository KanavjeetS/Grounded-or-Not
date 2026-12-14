import json
from copy import deepcopy
from pathlib import Path

import pytest

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app as cli
from grounded.impact_store import store_impact_review
from grounded.policy import compile_text_policies
from grounded.policy_diff import compare_snapshots


def snapshots(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "policy.txt").write_bytes("Intro 🧾.\r\n\r\nSame.\r\n\r\nSame.\r\n\r\nOld rule.".encode("utf-8"))
    (new / "policy.txt").write_bytes("New prefix.\r\n\r\nIntro 🧾.\r\n\r\nSame.\r\n\r\nNew rule.".encode("utf-8"))
    (old / "removed.txt").write_text("Only old.", encoding="utf-8")
    (new / "added.txt").write_text("Only new.", encoding="utf-8")
    return compile_text_policies(old), compile_text_policies(new)


def test_diff_tracks_exact_occurrences_and_source_spans(tmp_path):
    before, after = snapshots(tmp_path)
    result = compare_snapshots(before, after)
    assert result == compare_snapshots(before, after)
    assert {item["document"]: item["status"] for item in result["documents"]} == {
        "added.txt": "added", "policy.txt": "modified", "removed.txt": "removed"}
    assert [item["text"] for item in result["clauses"]["added"]] == ["Only new.", "New prefix.", "New rule."]
    assert sorted(item["text"] for item in result["clauses"]["removed"]) == ["Old rule.", "Only old.", "Same."]
    assert len(result["clauses"]["retained"]) == 2
    assert result["impact_computed"] is False
    for side, snapshot in (("before", before), ("after", after)):
        docs = {document["document_id"]: document["text"] for document in snapshot["documents"]}
        refs = [pair[side] for pair in result["clauses"]["retained"]]
        refs += result["clauses"]["removed" if side == "before" else "added"]
        for ref in refs:
            assert docs[ref["document"]][slice(*ref["chars"])] == ref["text"]


def test_identical_snapshot_has_no_content_changes(tmp_path):
    before, _ = snapshots(tmp_path)
    result = compare_snapshots(before, before)
    assert not result["clauses"]["added"] and not result["clauses"]["removed"]
    assert len(result["clauses"]["retained"]) == len(before["clauses"])
    assert all(item["status"] == "unchanged" for item in result["documents"])


def test_candidate_impact_finds_changed_dependencies_and_preserves_unverified_scope(tmp_path):
    before, after = snapshots(tmp_path)
    changed_clause = next(item["clause"] for item in compare_snapshots(before, after)["clauses"]["removed"])
    review = {
        "snapshot_id": before["snapshot_id"],
        "dependencies": {"method": "candidate_evidence_closure", "coverage_verified": False, "claims": [{
            "claim_id": "c1", "action": "receive_refund", "clauses": [changed_clause], "rules": [],
            "retrieval_status": "complete", "retrieval_complete": True, "closure_complete": True,
            "reference_links_verified": False, "coverage_verified": False,
        }]},
    }

    result = compare_snapshots(before, after, impact_reviews=[review])

    assert result["impact_computed"] is True
    assert result["impact_analysis"]["method"] == "candidate_dependency_intersection"
    assert result["impact_analysis"]["coverage_verified"] is False
    assert result["impact_analysis"]["potentially_impacted_claims"] == 1
    assert result["impact_analysis"]["results"] == [{
        "review_index": 0, "claim_id": "c1", "status": "candidate_dependency_match",
        "changed_clauses": [changed_clause], "changed_rules": [], "changed_rules_for_action": [],
        "coverage_verified": False,
    }]

    with pytest.raises(ValueError, match="before snapshot"):
        compare_snapshots(before, after, impact_reviews=[{**review, "snapshot_id": after["snapshot_id"]}])

    duplicate_claim = {**review, "dependencies": {**review["dependencies"],
        "claims": [review["dependencies"]["claims"][0], review["dependencies"]["claims"][0]]}}
    with pytest.raises(ValueError, match="duplicate claim IDs"):
        compare_snapshots(before, after, impact_reviews=[duplicate_claim])
    malformed = {**review, "dependencies": {**review["dependencies"], "coverage_verified": True}}
    with pytest.raises(ValueError, match="malformed"):
        compare_snapshots(before, after, impact_reviews=[malformed])
    wrong_method = {**review, "diagnostics_truncated": False, "dependencies": {
        **review["dependencies"], "method": "signed_phrase_diagnostic_dependencies",
    }}
    with pytest.raises(ValueError, match="malformed"):
        compare_snapshots(before, after, impact_reviews=[wrong_method])

    payload = {"before": before, "after": after, "impact_reviews": [review]}
    assert TestClient(api).post("/v1/snapshot-diff", json=payload).json() == result
    assert TestClient(api).post("/v1/snapshot-diff", json={**payload, "impact_reviews": [malformed]}).status_code == 422
    before_path, after_path, reviews_path = (tmp_path / name for name in ("impact-before.json", "impact-after.json", "reviews.json"))
    before_path.write_text(json.dumps(before), encoding="utf-8")
    after_path.write_text(json.dumps(after), encoding="utf-8")
    reviews_path.write_text(json.dumps([review]), encoding="utf-8")
    cli_result = CliRunner().invoke(cli, ["diff", str(before_path), str(after_path), "--impact-reviews", str(reviews_path)])
    assert cli_result.exit_code == 0 and json.loads(cli_result.stdout) == result
    database = tmp_path / "impact-reviews.sqlite3"
    store_impact_review(database, review)
    stored_result = CliRunner().invoke(cli, [
        "diff", str(before_path), str(after_path), "--impact-review-store", str(database),
    ])
    assert stored_result.exit_code == 0 and json.loads(stored_result.stdout) == result


def test_candidate_impact_matches_changed_rules_for_reviewed_action():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    before_rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    after_rules = deepcopy(before_rules)
    after_rules["rules"][0]["conditions"][0]["value"] = 30
    added = deepcopy(after_rules["rules"][0])
    added["rule_id"] = "refunds/new-action-rule"
    after_rules["rules"].append(added)
    review = {"snapshot_id": snapshot["snapshot_id"], "dependencies": {
        "method": "candidate_evidence_closure", "coverage_verified": False, "claims": [{
            "claim_id": "c1", "action": "receive_refund", "clauses": [], "rules": ["refunds/R-4.3"],
        }]}}

    result = compare_snapshots(snapshot, snapshot, before_rules, after_rules, [review])

    impact, = result["impact_analysis"]["results"]
    assert impact["changed_clauses"] == []
    assert impact["changed_rules"] == []
    assert impact["changed_rules_for_action"] == ["refunds/R-4.2", "refunds/new-action-rule"]


def test_required_fact_changes_are_reported_and_match_signed_diagnostic_dependencies(tmp_path):
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    before = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    after = deepcopy(before)
    source = next(rule["source"][0] for rule in before["rules"] if rule["rule_id"] == "refunds/R-4.3")
    after["rules"].append({
        "rule_id": "refunds/return-details", "kind": "OBLIGATION", "subject": "customer",
        "action": "receive_refund", "object": "item", "applies_to": {}, "conditions": [],
        "exceptions": [], "overridden_by": [], "materiality": "procedure", "source": [source],
        "review": {"status": "approved", "by": ["reviewer-a", "reviewer-b"]},
    })
    binding = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    after["claim_bindings"] = [{
        "binding_id": "refunds/return-window-30-days-v1", "phrase": "30 days", "claim": binding["claim"],
        "registry": binding["registry"] | {"must_mention": [{
            "id": "refunds/return-details", "rule_id": "refunds/return-details",
            "fact": "Include the order number.", "phrases": ["order number"],
        }]}, "review": {"status": "approved", "by": ["reviewer-a", "reviewer-b"]},
    }]
    review = {"snapshot_id": snapshot["snapshot_id"], "diagnostics_truncated": False, "dependencies": {
        "method": "signed_phrase_diagnostic_dependencies", "coverage_verified": False, "claims": [{
            "claim_id": "c1", "action": "receive_refund", "clauses": [], "rules": [],
            "binding_ids": ["refunds/return-window-30-days-v1"], "binding_phrases": ["30 days"],
            "required_fact_ids": [],
        }]}}

    result = compare_snapshots(snapshot, snapshot, before, after, [review])

    assert result["required_facts"] == [{
        "binding_id": "refunds/return-window-30-days-v1", "fact_id": "refunds/return-details",
        "status": "added", "before": None,
        "after": {"id": "refunds/return-details", "rule_id": "refunds/return-details",
                  "fact": "Include the order number.", "phrases": ["order number"]},
    }]
    impact, = result["impact_analysis"]["results"]
    assert impact["changed_required_facts"] == ["refunds/return-details"]
    paths = [tmp_path / name for name in ("snapshot.json", "before-rules.json", "after-rules.json", "reviews.json")]
    for path, value in zip(paths, (snapshot, before, after, [review])):
        path.write_text(json.dumps(value), encoding="utf-8")
    table = CliRunner().invoke(cli, [
        "diff", str(paths[0]), str(paths[0]), "--before-rules", str(paths[1]), "--after-rules", str(paths[2]),
        "--impact-reviews", str(paths[3]), "--format", "table",
    ])
    assert table.exit_code == 0
    assert "REQUIRED FACT ADDED" in table.stdout and "refunds/return-details" in table.stdout
    assert "REVIEW 1 CLAIM c1" in table.stdout and "required fact refunds/return-details" in table.stdout


def test_cli_and_api_compare_same_snapshots_and_reject_tampering(tmp_path):
    before, after = snapshots(tmp_path)
    expected = compare_snapshots(before, after)
    response = TestClient(api).post("/v1/snapshot-diff", json={"before": before, "after": after})
    assert response.status_code == 200 and response.json() == expected
    paths = [tmp_path / "before.json", tmp_path / "after.json"]
    for path, value in zip(paths, (before, after)):
        path.write_text(json.dumps(value), encoding="utf-8")
    runner = CliRunner()
    response = runner.invoke(cli, ["diff", *map(str, paths)])
    assert response.exit_code == 0 and json.loads(response.stdout) == expected
    assert "3 added, 3 removed" in runner.invoke(cli, ["diff", *map(str, paths), "--format", "table"]).stdout
    after["documents"][0]["text"] = "tampered"
    assert TestClient(api).post("/v1/snapshot-diff", json={"before": before, "after": after}).status_code == 422


def test_rule_and_ontology_comparison_validates_both_versions(tmp_path):
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    before = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    after = deepcopy(before)
    after["rules"][0]["conditions"][0]["value"] = 30
    after["rules"][0]["review"]["status"] = "approved"
    added = deepcopy(after["rules"][0])
    added["rule_id"] = "refunds/new"
    after["rules"].append(added)
    after["ontology"]["days_since_delivery"]["maximum"] = 365
    after["ontology"]["new_flag"] = {"type": "boolean"}
    result = compare_snapshots(snapshot, snapshot, before, after)
    rules = {rule["rule_id"]: rule for rule in result["rules"]}
    assert rules["refunds/R-4.2"]["status"] == "modified"
    assert rules["refunds/R-4.2"]["changed_fields"] == ["conditions", "review"]
    assert rules["refunds/R-4.3"]["status"] == "unchanged"
    assert rules["refunds/new"]["status"] == "added"
    assert {item["variable"]: item["status"] for item in result["ontology"]}["new_flag"] == "added"
    assert next(item for item in result["ontology"] if item["variable"] == "days_since_delivery")["changed_fields"] == ["maximum"]
    assert result["impact_computed"] is False
    with pytest.raises(ValueError, match="Both"):
        compare_snapshots(snapshot, snapshot, before, None)
    invalid = deepcopy(after)
    invalid["rules"][0]["source"][0]["clause"] = "missing"
    with pytest.raises(ValueError, match="Invalid after rule set"):
        compare_snapshots(snapshot, snapshot, before, invalid)

    payload = {"before": snapshot, "after": snapshot, "before_rules": before, "after_rules": after}
    response = TestClient(api).post("/v1/snapshot-diff", json=payload)
    assert response.status_code == 200 and response.json() == result
    paths = []
    for key, value in payload.items():
        path = tmp_path / f"{key}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        paths.append(path)
    response = CliRunner().invoke(cli, ["diff", str(paths[0]), str(paths[1]), "--before-rules", str(paths[2]), "--after-rules", str(paths[3])])
    assert response.exit_code == 0 and json.loads(response.stdout) == result
