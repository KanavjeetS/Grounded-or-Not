import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from grounded.cli import app
from grounded.policy import compile_text_policies
from grounded.rule_analysis import analyze_rules


@pytest.fixture
def policy_case(tmp_path):
    directory = tmp_path / "policies"
    directory.mkdir()
    (directory / "refunds.txt").write_text("Unused items may be returned within 14 days.\n\nClearance items are final sale.", encoding="utf-8")
    snapshot = compile_text_policies(directory)
    first, second = snapshot["clauses"]
    base = {"subject": "customer", "action": "return_item", "object": "item", "overridden_by": [],
            "materiality": "eligibility", "review": {"status": "proposed", "by": []}}
    permission = {**base, "rule_id": "allow", "kind": "PERMISSION",
                  "conditions": [{"var": "days", "op": "<=", "value": 14, "unit": "calendar_day", "anchor": "delivery"},
                                 {"var": "condition", "op": "==", "value": "unused"}],
                  "exceptions": ["clearance"], "source": [{"clause": first["clause_id"], "chars": first["chars"]}]}
    exclusion = {**base, "rule_id": "clearance", "kind": "PROHIBITION",
                 "conditions": [{"var": "category", "op": "==", "value": "clearance"}], "exceptions": [],
                 "source": [{"clause": second["clause_id"], "chars": second["chars"]}]}
    rules = {"schema_version": "0.1", "ontology": {
        "days": {"type": "integer", "unit": "calendar_day", "anchor": "delivery"},
        "condition": {"type": "enum", "values": ["unused", "used"]},
        "category": {"type": "enum", "values": ["regular", "clearance"]}},
        "rules": [permission, exclusion]}
    return snapshot, rules


def test_missing_context_and_triggered_exception_are_explicit(policy_case):
    snapshot, rules = policy_case
    result = analyze_rules(rules, snapshot, {"category": "clearance"})
    assert result["rules"] == [{"rule_id": "allow", "status": "POSSIBLE"}, {"rule_id": "clearance", "status": "APPLICABLE"}]
    overlap = result["opposing_rule_overlaps"][0]
    assert overlap["status"] == "OVERLAP"
    assert overlap["links"] == [{"source": "allow", "relation": "exceptions", "target": "clearance"}]
    result = analyze_rules(rules, snapshot, {"category": "clearance", "days": 15})
    assert result["rules"][0]["status"] == "INAPPLICABLE"
    assert result["opposing_rule_overlaps"] == []


def test_unsatisfiable_and_effective_rules(policy_case):
    snapshot, rules = policy_case
    rules["rules"][0]["conditions"].append({"var": "days", "op": ">", "value": 14, "unit": "calendar_day", "anchor": "delivery"})
    assert analyze_rules(rules, snapshot)["rules"][0]["status"] == "UNSATISFIABLE"
    rules["rules"][1]["effective"] = {"from": "2026-01-01", "to": "2027-01-01"}
    with pytest.raises(ValueError, match="as-of"):
        analyze_rules(rules, snapshot)
    result = analyze_rules(rules, snapshot, as_of="2027-01-01")
    assert result["rules"][1]["status"] == "OUTSIDE_EFFECTIVE_PERIOD"


def test_analysis_rejects_invalid_context_and_cli_uses_snapshot(policy_case, tmp_path):
    snapshot, rules = policy_case
    with pytest.raises(ValueError, match="context"):
        analyze_rules(rules, snapshot, {"days": True})
    with pytest.raises(ValueError, match="context"):
        analyze_rules(rules, snapshot, {"category": "unknown"})
    snapshot_file = tmp_path / "snapshot.json"
    rules_file = tmp_path / "rules.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    rules_file.write_text(json.dumps(rules), encoding="utf-8")
    result = CliRunner().invoke(app, ["analyze-rules", str(rules_file), "--snapshot", str(snapshot_file)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["opposing_rule_overlaps"][0]["rules"] == ["allow", "clearance"]


def test_rule_order_does_not_change_analysis(policy_case):
    snapshot, rules = policy_case
    expected = analyze_rules(rules, snapshot, {"category": "clearance"})
    rules["rules"].reverse()
    assert analyze_rules(rules, snapshot, {"category": "clearance"}) == expected


def test_documented_example_matches_compiled_sources():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    context = json.loads((base / "clearance-context.json").read_text(encoding="utf-8"))
    result = analyze_rules(rules, snapshot, context)
    assert [entry["status"] for entry in result["rules"]] == ["APPLICABLE", "APPLICABLE"]
    assert result["opposing_rule_overlaps"][0]["links"][0]["relation"] == "exceptions"
