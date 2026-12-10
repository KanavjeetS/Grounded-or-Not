import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.action_reasoning import analyze_action
from grounded.api import app as api
from grounded.cli import app as cli
from grounded.policy import compile_text_policies, validate_exception_graph
from grounded.rule_analysis import analyze_rules
from grounded.symbolic import is_effective


def policy_pair(tmp_path, permission_rank=10, prohibition_rank=10,
                permission_conditions=None, prohibition_conditions=None,
                permission_effective=None, prohibition_effective=None):
    (tmp_path / "permission.txt").write_text("Customers may return items.", encoding="utf-8")
    (tmp_path / "prohibition.txt").write_text("Clearance items are final sale.", encoding="utf-8")
    end = {"from": "2026-01-01", "to": "2027-01-01"}
    snapshot = compile_text_policies(tmp_path, metadata={"schema_version": "0.1", "documents": {
        "permission.txt": {"owner": "Returns", "effective": permission_effective or end, "precedence": permission_rank},
        "prohibition.txt": {"owner": "Sales", "effective": prohibition_effective or end, "precedence": prohibition_rank},
    }})
    p_clause, b_clause = snapshot["clauses"]
    base = {"subject": "customer", "action": "return", "object": "item", "exceptions": [], "overridden_by": [],
            "materiality": "eligibility", "review": {"status": "proposed", "by": []}}
    permission = {**base, "rule_id": "permission", "kind": "PERMISSION", "conditions": permission_conditions or [],
                  "source": [{"clause": p_clause["clause_id"], "chars": p_clause["chars"]}]}
    prohibition = {**base, "rule_id": "prohibition", "kind": "PROHIBITION", "conditions": prohibition_conditions or [],
                   "source": [{"clause": b_clause["clause_id"], "chars": b_clause["chars"]}]}
    ontology = {"category": {"type": "enum", "values": ["regular", "clearance"]}}
    return snapshot, {"schema_version": "0.1", "ontology": ontology, "rules": [permission, prohibition]}


def test_source_effective_dates_are_half_open_and_require_as_of(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=20, prohibition_rank=10)
    with pytest.raises(ValueError, match="as-of"):
        analyze_rules(rules, snapshot)
    assert [rule["status"] for rule in analyze_rules(rules, snapshot, as_of="2025-12-31")["rules"]] == [
        "OUTSIDE_EFFECTIVE_PERIOD", "OUTSIDE_EFFECTIVE_PERIOD"]
    assert [rule["status"] for rule in analyze_rules(rules, snapshot, as_of="2026-01-01")["rules"]] == [
        "APPLICABLE", "APPLICABLE"]
    assert [rule["status"] for rule in analyze_rules(rules, snapshot, as_of="2027-01-01")["rules"]] == [
        "OUTSIDE_EFFECTIVE_PERIOD", "OUTSIDE_EFFECTIVE_PERIOD"]
    with pytest.raises(ValueError, match="as-of"):
        analyze_action(snapshot, rules, "customer", "return", "item")
    assert analyze_action(snapshot, rules, "customer", "return", "item", as_of="2027-01-01")["status"] == "UNGOVERNED"


def test_effective_rule_fails_closed_without_as_of():
    with pytest.raises(ValueError, match="as-of date is required"):
        is_effective({"effective": {"from": "2026-01-01", "to": None}}, None)


def test_rule_analysis_rejects_modified_source_metadata(tmp_path):
    snapshot, rules = policy_pair(tmp_path)
    snapshot["documents"][0]["metadata"]["precedence"] += 1
    with pytest.raises(ValueError, match="integrity"):
        analyze_rules(rules, snapshot, as_of="2026-06-01")


def test_unique_document_rank_resolves_equal_scope_opposition(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=20, prohibition_rank=10)
    analysis = analyze_rules(rules, snapshot, as_of="2026-06-01")
    overlap = analysis["opposing_rule_overlaps"][0]
    assert overlap["resolution_status"] == "RESOLVED_BY_DOCUMENT_PRECEDENCE"
    assert overlap["higher_precedence_rule"] == "permission"
    result = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    assert result["status"] == "ALWAYS_ALLOWED"
    assert result["rule_conflict_resolutions"] == [{
        "higher_precedence_rule": "permission", "lower_precedence_rule": "prohibition",
        "resolution_basis": "DOCUMENT_PRECEDENCE", "higher_precedence": 20, "lower_precedence": 10,
    }]


def test_document_precedence_matches_across_api_and_cli(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=20, prohibition_rank=10)
    expected = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    payload = {"snapshot": snapshot, "rules": rules, "subject": "customer", "action": "return", "object": "item",
               "as_of": "2026-06-01"}
    assert TestClient(api).post("/v1/action-analysis", json=payload).json() == expected

    snapshot_file, rules_file = tmp_path / "snapshot.json", tmp_path / "rules.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    result = CliRunner().invoke(cli, ["analyze-action", str(rules_file), "--snapshot", str(snapshot_file),
                                      "--subject", "customer", "--action", "return", "--object", "item",
                                      "--as-of", "2026-06-01"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == expected


def test_explicit_override_precedes_scope_and_document_rank(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=10, prohibition_rank=100)
    permission, prohibition = rules["rules"]
    prohibition["applies_to"] = {"category": ["clearance"]}
    permission["exceptions"] = [prohibition["rule_id"]]
    prohibition["overridden_by"] = [permission["rule_id"]]
    context = {"category": "clearance"}

    result = analyze_action(snapshot, rules, "customer", "return", "item", context, "2026-06-01")
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]

    assert result["status"] == "ALWAYS_ALLOWED"
    assert result["rule_conflict_resolutions"][0]["resolution_basis"] == "EXPLICIT_OVERRIDE"
    assert overlap["resolution_status"] == "RESOLVED_BY_EXPLICIT_OVERRIDE"
    assert overlap["higher_precedence_rule"] == permission["rule_id"]


def test_cyclic_explicit_override_is_ambiguous(tmp_path):
    snapshot, rules = policy_pair(tmp_path)
    permission, prohibition = rules["rules"]
    permission["overridden_by"] = [prohibition["rule_id"]]
    prohibition["overridden_by"] = [permission["rule_id"]]

    result = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]

    assert result["status"] == "AMBIGUOUS"
    assert "cycle" in result["reason"]
    assert overlap["resolution_status"] == "AMBIGUOUS_OVERRIDE_CYCLE"


def test_later_effective_source_date_breaks_equal_document_rank_tie(tmp_path):
    snapshot, rules = policy_pair(
        tmp_path, permission_rank=10, prohibition_rank=10,
        permission_effective={"from": "2026-04-01", "to": "2027-01-01"},
        prohibition_effective={"from": "2026-01-01", "to": "2027-01-01"},
    )

    result = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]

    assert result["status"] == "ALWAYS_ALLOWED"
    assert result["rule_conflict_resolutions"][0]["resolution_basis"] == "LATER_EFFECTIVE_DATE"
    assert overlap["resolution_status"] == "RESOLVED_BY_LATER_EFFECTIVE_DATE"
    assert overlap["higher_precedence_rule"] == "permission"


def test_document_rank_precedes_later_effective_date(tmp_path):
    snapshot, rules = policy_pair(
        tmp_path, permission_rank=10, prohibition_rank=20,
        permission_effective={"from": "2026-04-01", "to": "2027-01-01"},
        prohibition_effective={"from": "2026-01-01", "to": "2027-01-01"},
    )

    result = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]

    assert result["status"] == "ALWAYS_DENIED"
    assert result["rule_conflict_resolutions"][0]["resolution_basis"] == "DOCUMENT_PRECEDENCE"
    assert overlap["resolution_status"] == "RESOLVED_BY_DOCUMENT_PRECEDENCE"
    assert overlap["higher_precedence_rule"] == "prohibition"


def test_equal_document_rank_remains_ambiguous(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=10, prohibition_rank=10)
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]
    assert overlap["resolution_status"] == "UNRESOLVED_PRECEDENCE_TIE"
    result = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    assert result["status"] == "AMBIGUOUS"


def test_validate_rules_cli_blocks_unresolved_active_precedence(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=10, prohibition_rank=10)
    snapshot_path, rules_path = tmp_path / "snapshot.json", tmp_path / "rules.json"
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    runner = CliRunner()

    missing_as_of = runner.invoke(cli, ["validate-rules", str(rules_path), "--snapshot", str(snapshot_path)])
    unresolved = runner.invoke(cli, ["validate-rules", str(rules_path), "--snapshot", str(snapshot_path),
                                     "--as-of", "2026-06-01"])

    assert missing_as_of.exit_code == 2
    assert "as-of date is required" in missing_as_of.output
    assert unresolved.exit_code == 2
    assert "Unresolved overlap" in unresolved.output

    resolved_dir = tmp_path / "resolved"
    resolved_dir.mkdir()
    resolved_snapshot, resolved_rules = policy_pair(resolved_dir, permission_rank=20, prohibition_rank=10)
    snapshot_path.write_text(json.dumps(resolved_snapshot), encoding="utf-8")
    rules_path.write_text(json.dumps(resolved_rules), encoding="utf-8")
    resolved = runner.invoke(cli, ["validate-rules", str(rules_path), "--snapshot", str(snapshot_path),
                                   "--as-of", "2026-06-01"])
    assert resolved.exit_code == 0, resolved.output


def test_rule_analysis_and_cli_reject_invalid_exception_graphs(tmp_path):
    snapshot, rules = policy_pair(tmp_path)
    permission, prohibition = rules["rules"]
    permission["exceptions"] = [prohibition["rule_id"]]
    prohibition["exceptions"] = [permission["rule_id"]]
    with pytest.raises(ValueError, match="Exception graph contains a cycle"):
        analyze_rules(rules, snapshot, as_of="2026-06-01")

    snapshot_path, rules_path = tmp_path / "snapshot.json", tmp_path / "rules.json"
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    result = CliRunner().invoke(cli, ["validate-rules", str(rules_path), "--snapshot", str(snapshot_path),
                                     "--as-of", "2026-06-01"])
    assert result.exit_code == 2
    assert "Invalid exception graph" in result.output
    assert "cycle" in result.output

    prohibition["exceptions"] = []
    prohibition["kind"] = "PERMISSION"
    with pytest.raises(ValueError, match="opposite kind"):
        analyze_rules(rules, snapshot, as_of="2026-06-01")


def test_exception_graph_depth_limit_does_not_report_a_cycle():
    rules = []
    for index in range(33):
        rules.append({"rule_id": str(index), "kind": "PERMISSION" if index % 2 == 0 else "PROHIBITION",
                      "subject": "customer", "action": "return", "object": "item",
                      "exceptions": [str(index + 1)] if index < 32 else []})
    errors = validate_exception_graph({"rules": rules})
    assert errors == ["Exception graph exceeds the supported depth limit of 32."]


def test_narrower_rule_condition_does_not_precede_document_rank(tmp_path):
    snapshot, rules = policy_pair(
        tmp_path, permission_rank=100, prohibition_rank=0,
        prohibition_conditions=[{"var": "category", "op": "==", "value": "clearance"}])
    context_free = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    assert context_free["status"] == "ALWAYS_ALLOWED"
    assert context_free["rule_conflict_resolutions"][0]["resolution_basis"] == "DOCUMENT_PRECEDENCE"
    clearance = analyze_action(snapshot, rules, "customer", "return", "item",
                               {"category": "clearance"}, "2026-06-01")
    assert clearance["status"] == "ALWAYS_ALLOWED"
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]
    assert overlap["resolution_status"] == "RESOLVED_BY_DOCUMENT_PRECEDENCE"


def test_narrower_segment_scope_precedes_document_rank(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=100, prohibition_rank=0)
    rules["rules"][1]["applies_to"] = {"category": ["clearance"]}
    context_free = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    assert context_free["status"] == "DEPENDS_ON_CONTEXT"
    assert context_free["rule_conflict_resolutions"][0]["resolution_basis"] == "RULE_SCOPE_SPECIFICITY"
    clearance = analyze_action(snapshot, rules, "customer", "return", "item",
                               {"category": "clearance"}, "2026-06-01")
    assert clearance["status"] == "ALWAYS_DENIED"
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]
    assert overlap["resolution_status"] == "RESOLVED_BY_RULE_SCOPE_SPECIFICITY"


def test_specificity_uses_intersections_across_segment_variables(tmp_path):
    snapshot, rules = policy_pair(tmp_path, permission_rank=100, prohibition_rank=0)
    rules["ontology"].update({
        "region": {"type": "enum", "values": ["EU", "UK"]},
        "plan": {"type": "enum", "values": ["basic", "premium"]},
    })
    permission, prohibition = rules["rules"]
    permission["applies_to"] = {"region": ["EU", "UK"], "plan": ["basic", "premium"]}
    prohibition["applies_to"] = {"region": ["EU"], "plan": ["premium"]}

    open_result = analyze_action(snapshot, rules, "customer", "return", "item", as_of="2026-06-01")
    assert open_result["status"] == "DEPENDS_ON_CONTEXT"
    assert open_result["rule_conflict_resolutions"][0]["resolution_basis"] == "RULE_SCOPE_SPECIFICITY"
    assert analyze_action(snapshot, rules, "customer", "return", "item",
                          {"region": "EU", "plan": "premium"}, "2026-06-01")["status"] == "ALWAYS_DENIED"
    assert analyze_action(snapshot, rules, "customer", "return", "item",
                          {"region": "EU", "plan": "basic"}, "2026-06-01")["status"] == "ALWAYS_ALLOWED"
    assert analyze_action(snapshot, rules, "customer", "return", "item",
                          {"region": "UK", "plan": "premium"}, "2026-06-01")["status"] == "ALWAYS_ALLOWED"
    overlap = analyze_rules(rules, snapshot, as_of="2026-06-01")["opposing_rule_overlaps"][0]
    assert overlap["resolution_status"] == "RESOLVED_BY_RULE_SCOPE_SPECIFICITY"


def test_a_rule_with_mixed_source_dates_or_ranks_is_not_selected(tmp_path):
    (tmp_path / "a.txt").write_text("First source.", encoding="utf-8")
    (tmp_path / "b.txt").write_text("Second source.", encoding="utf-8")
    (tmp_path / "c.txt").write_text("Opposing rule.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path, metadata={"schema_version": "0.1", "documents": {
        "a.txt": {"owner": "A", "effective": {"from": "2026-01-01", "to": "2027-01-01"}, "precedence": 10},
        "b.txt": {"owner": "B", "effective": {"from": "2026-01-01", "to": "2027-01-01"}, "precedence": 20},
        "c.txt": {"owner": "C", "effective": {"from": "2026-01-01", "to": "2027-01-01"}, "precedence": 5},
    }})
    a, b, c = snapshot["clauses"]
    base = {"subject": "customer", "action": "return", "object": "item", "conditions": [], "exceptions": [],
            "overridden_by": [], "materiality": "eligibility", "review": {"status": "proposed", "by": []}}
    permission = {**base, "rule_id": "permission", "kind": "PERMISSION", "source": [
        {"clause": a["clause_id"], "chars": a["chars"]}, {"clause": b["clause_id"], "chars": b["chars"]}]}
    prohibition = {**base, "rule_id": "prohibition", "kind": "PROHIBITION",
                   "source": [{"clause": c["clause_id"], "chars": c["chars"]}]}
    rule_set = {"schema_version": "0.1", "ontology": {}, "rules": [permission, prohibition]}
    result = analyze_action(snapshot, rule_set, "customer", "return", "item", as_of="2026-06-01")
    assert result["status"] == "UNSUPPORTED_RULESET"
    assert result["unresolved_metadata_rules"] == ["permission"]
