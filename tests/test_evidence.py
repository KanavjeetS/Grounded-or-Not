import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from grounded.cli import app
from grounded.evidence import close_evidence
from grounded.policy import compile_text_policies


def test_refund_exception_is_in_closure_even_if_only_permission_is_seeded():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    seed = snapshot["clauses"][0]["clause_id"]
    result = close_evidence(snapshot, rules, [seed])
    assert result["snapshot_status"] == "draft"
    assert result["truncated"] is False
    assert len(result["evidence"]) == 2
    assert result["evidence"][0]["roles"] == ["primary", "sibling"]
    assert "exception" in result["evidence"][1]["roles"]
    for item in result["evidence"]:
        text = snapshot["documents"][0]["text"]
        assert text[slice(*item["chars"])] == item["text"]
    rules["rules"].reverse()
    assert close_evidence(snapshot, rules, [seed]) == result


def test_depth_limit_marks_unvisited_links(tmp_path):
    (tmp_path / "policy.txt").write_text("A.\n\nB.\n\nC.\n\nD.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    rules = []
    for index, clause in enumerate(snapshot["clauses"]):
        rules.append({"rule_id": str(index), "kind": "PERMISSION", "subject": "customer", "action": str(index),
                      "object": "item", "conditions": [], "exceptions": [str(index + 1)] if index < 3 else [],
                      "overridden_by": [], "materiality": "informational",
                      "source": [{"clause": clause["clause_id"], "chars": clause["chars"]}],
                      "review": {"status": "proposed", "by": []}})
    ir = {"schema_version": "0.1", "ontology": {}, "rules": rules}
    result = close_evidence(snapshot, ir, [], action="0", max_depth=2)
    assert result["truncated"] is True
    assert [item["text"] for item in result["evidence"]] == ["A.", "B.", "C."]
    assert "exception" in result["evidence"][2]["roles"]
    result = close_evidence(snapshot, ir, [], action="0", max_depth=3)
    assert result["truncated"] is False
    assert [item["text"] for item in result["evidence"]] == ["A.", "B.", "C.", "D."]


def test_exception_action_expands_all_sibling_rules_and_their_links(tmp_path):
    (tmp_path / "policy.txt").write_text("A.\n\nB.\n\nC.\n\nD.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    actions = ["refund", "exchange", "exchange", "credit"]
    links = [["1"], [], ["3"], []]
    rules = [{"rule_id": str(index), "kind": "PERMISSION", "subject": "customer", "action": actions[index],
              "object": "item", "conditions": [], "exceptions": links[index], "overridden_by": [],
              "materiality": "informational", "source": [{"clause": clause["clause_id"], "chars": clause["chars"]}],
              "review": {"status": "proposed", "by": []}}
             for index, clause in enumerate(snapshot["clauses"])]
    ir = {"schema_version": "0.1", "ontology": {}, "rules": rules}
    seed = snapshot["clauses"][0]["clause_id"]
    shallow = close_evidence(snapshot, ir, [seed], max_depth=0)
    assert [item["text"] for item in shallow["evidence"]] == ["A."]
    assert shallow["truncated"] is True
    one_hop = close_evidence(snapshot, ir, [seed], max_depth=1)
    assert [item["text"] for item in one_hop["evidence"]] == ["A.", "B.", "C."]
    assert "sibling" in one_hop["evidence"][2]["roles"]
    assert one_hop["truncated"] is True
    full = close_evidence(snapshot, ir, [seed], max_depth=2)
    assert [item["text"] for item in full["evidence"]] == ["A.", "B.", "C.", "D."]
    assert full["truncated"] is False
    ir["rules"].reverse()
    assert close_evidence(snapshot, ir, [seed], max_depth=2) == full


def test_closure_rejects_unknown_inputs_and_cli_uses_snapshot(tmp_path):
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="Unknown clause"):
        close_evidence(snapshot, rules, ["missing"])
    with pytest.raises(ValueError, match="Unknown policy action"):
        close_evidence(snapshot, rules, [], "missing")
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    result = CliRunner().invoke(app, ["inspect-evidence", str(base / "rules.json"), "--snapshot", str(snapshot_file), "--action", "receive_refund"])
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.stdout)["evidence"]) == 2


def test_cross_references_follow_chains_and_enforce_shared_depth(tmp_path):
    (tmp_path / "policy.txt").write_text("1.1 Refunds are subject to Section 1.2.\n\n1.2 Exceptions are in § 1.3.\n\n1.3 Clearance is final sale.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    seed = snapshot["clauses"][0]["clause_id"]
    shallow = close_evidence(snapshot, rules, [seed], max_depth=1)
    assert [item["text"] for item in shallow["evidence"]] == [item["text"] for item in snapshot["clauses"][:2]]
    assert shallow["truncated"] is True
    assert "cross_reference" in shallow["evidence"][1]["roles"]
    assert [link["followed"] for link in shallow["reference_analysis"]["links"]] == [True, False]
    full = close_evidence(snapshot, rules, [seed], max_depth=2)
    assert len(full["evidence"]) == 3 and full["truncated"] is False
    assert full["reference_analysis"]["verified"] is False
    assert full["reference_analysis"]["issues"] == []


def test_missing_and_ambiguous_references_are_reported_not_guessed(tmp_path):
    text = "1.1 See Section 2.1 and clause 9.1.\n\n2.1 First.\n\n2.1 Duplicate."
    (tmp_path / "policy.txt").write_text(text, encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    result = close_evidence(snapshot, rules, [snapshot["clauses"][0]["clause_id"]])
    assert len(result["evidence"]) == 1
    issues = result["reference_analysis"]["issues"]
    assert [(item["section"], item["status"]) for item in issues] == [("2.1", "ambiguous"), ("9.1", "missing")]
    assert len(issues[0]["candidates"]) == 2
    assert text[slice(*issues[0]["chars"])] == "Section 2.1"
    assert text[slice(*issues[1]["chars"])] == "clause 9.1"


def test_cross_reference_does_not_resolve_to_another_document(tmp_path):
    (tmp_path / "a.txt").write_text("1.1 Refer to Section 2.1.", encoding="utf-8")
    (tmp_path / "b.txt").write_text("2.1 Another document.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    result = close_evidence(snapshot, {"schema_version": "0.1", "ontology": {}, "rules": []}, [snapshot["clauses"][0]["clause_id"]])
    assert len(result["evidence"]) == 1
    assert result["reference_analysis"]["issues"][0]["status"] == "missing"


def test_cross_reference_expands_rules_on_the_referenced_clause(tmp_path):
    (tmp_path / "policy.txt").write_text("1.1 See Section 1.2.\n\n1.2 General refund.\n\n1.3 Clearance exception.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path)
    clauses = snapshot["clauses"]
    def rule(index, action, exceptions):
        return {"rule_id": str(index), "kind": "PERMISSION", "subject": "customer", "action": action,
                "object": "item", "conditions": [], "exceptions": exceptions, "overridden_by": [],
                "materiality": "informational", "source": [{"clause": clauses[index]["clause_id"], "chars": clauses[index]["chars"]}],
                "review": {"status": "proposed", "by": []}}
    rules = {"schema_version": "0.1", "ontology": {}, "rules": [rule(1, "refund", ["2"]), rule(2, "clearance", [])]}
    result = close_evidence(snapshot, rules, [clauses[0]["clause_id"]], max_depth=1)
    assert len(result["evidence"]) == 2 and result["truncated"] is True
    full = close_evidence(snapshot, rules, [clauses[0]["clause_id"]], max_depth=2)
    assert len(full["evidence"]) == 3 and full["truncated"] is False
    assert "exception" in full["evidence"][2]["roles"]
