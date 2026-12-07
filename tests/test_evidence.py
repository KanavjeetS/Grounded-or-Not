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
