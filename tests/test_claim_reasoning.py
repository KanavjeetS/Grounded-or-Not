import json
from copy import deepcopy
from pathlib import Path

import pytest
import z3
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.claim_reasoning import diagnose_claim
from grounded.policy_test_generation import generate_policy_test_candidates
from grounded.cli import app as cli
from grounded.policy import compile_text_policies
from grounded.symbolic import SymbolicPolicy


@pytest.fixture
def inputs():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    registry = json.loads((base / "required-facts.json").read_text(encoding="utf-8"))
    claim = {"subject": "customer", "action": "receive_refund", "object": "item",
             "conditions": [dict(rules["rules"][0]["conditions"][0])]}
    return snapshot, rules, registry, claim


def test_supported_omitted_and_contradicted(inputs):
    snapshot, rules, registry, claim = inputs
    omitted = diagnose_claim(snapshot, rules, claim, registry)
    assert omitted["diagnostic_verdict"] == "CONDITION_OMITTED"
    assert omitted["open_or_unsatisfied_conditions"] == registry["conditions"]
    assert omitted["initial_analysis"]["defaulted_exceptions"] == ["refunds/R-4.3"]
    assert omitted["coverage_verified"] is False
    assert omitted["registry_review_verified"] is False
    claim["conditions"] += rules["rules"][0]["conditions"][1:]
    assert diagnose_claim(snapshot, rules, claim, registry)["diagnostic_verdict"] == "SUPPORTED"
    claim["conditions"][0]["value"] = 30
    result = diagnose_claim(snapshot, rules, claim, registry)
    assert result["diagnostic_verdict"] == "CONTRADICTED"
    assert 14 < result["conditioned_analysis"]["denied_example"]["facts"]["days_since_delivery"] <= 30


def test_policy_test_candidates_follow_registry_and_are_review_only(inputs):
    snapshot, rules, registry, _ = inputs
    result = generate_policy_test_candidates(snapshot, rules, registry)
    assert result["summary"] == {"generated": 4, "excluded": 0}
    assert result["generation_status"] == "DRAFT_REQUIRES_POLICY_OWNER_REVIEW"
    assert result["coverage_verified"] is False
    assert result["registry_review_verified"] is False
    assert result["natural_language_coverage"] is False
    cases = {case["case_id"]: case for case in result["cases"]}
    assert cases["refunds/R-4.2:support"]["observed_diagnostic_verdict"] == "SUPPORTED"
    assert cases["refunds/R-4.2:omit:1"]["observed_diagnostic_verdict"] == "CONDITION_OMITTED"
    assert cases["refunds/R-4.2:omit:2"]["observed_diagnostic_verdict"] == "CONDITION_OMITTED"
    assert cases["refunds/R-4.2:contradict:0"]["observed_diagnostic_verdict"] == "CONTRADICTED"


def test_policy_test_candidates_api_and_cli(inputs, tmp_path):
    snapshot, rules, registry, _ = inputs
    response = TestClient(api).post("/v1/policy-test-candidates", json={
        "snapshot": snapshot, "rules": rules, "registry": registry,
    })
    assert response.status_code == 200
    assert response.json()["summary"]["generated"] == 4

    paths = {}
    for name, value in {"snapshot": snapshot, "rules": rules, "registry": registry}.items():
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    result = CliRunner().invoke(cli, ["generate-policy-tests", str(paths["rules"]),
                                      "--snapshot", str(paths["snapshot"]),
                                      "--registry", str(paths["registry"])])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["summary"]["generated"] == 4


def test_exception_handling_and_context(inputs):
    snapshot, rules, registry, claim = inputs
    claim["conditions"] += rules["rules"][0]["conditions"][1:]
    assert diagnose_claim(snapshot, rules, claim, registry, {"item.category": "clearance"})["diagnostic_verdict"] == "CONTRADICTED"
    registry["exception_ids"] = ["refunds/R-4.3"]
    result = diagnose_claim(snapshot, rules, claim, registry)
    assert result["diagnostic_verdict"] == "CONDITION_OMITTED"
    assert result["open_or_triggered_exceptions"] == [{"rule_id": "refunds/R-4.3", "state": "open"}]
    result = diagnose_claim(snapshot, rules, claim, registry, {"item.category": "clearance"})
    assert result["diagnostic_verdict"] == "CONTRADICTED"
    assert result["open_or_triggered_exceptions"][0]["state"] == "triggered"


def test_nested_exception_claim_diagnosis_abstains_until_facts_are_mapped(inputs):
    snapshot, rules, registry, claim = inputs
    permission, prohibition = rules["rules"]
    rules["ontology"]["item.defective"] = {"type": "boolean"}
    prohibition["exceptions"] = ["refunds/R-4.4"]
    nested = deepcopy(permission)
    nested.update({"rule_id": "refunds/R-4.4",
                   "conditions": [{"var": "item.defective", "op": "==", "value": True}],
                   "exceptions": [], "overridden_by": []})
    rules["rules"].append(nested)
    result = diagnose_claim(snapshot, rules, claim, registry)
    assert result["diagnostic_verdict"] == "ABSTAIN"
    assert "nested exception trees" in result["reason"]


def test_partially_known_exception_defaults_only_when_claim_does_not_constrain_it(inputs):
    snapshot, rules, registry, claim = inputs
    rules["ontology"]["special"] = {"type": "boolean"}
    rules["rules"][1]["conditions"].append({"var": "special", "op": "==", "value": True})
    claim["conditions"] += rules["rules"][0]["conditions"][1:]
    result = diagnose_claim(snapshot, rules, claim, registry, {"item.category": "clearance"})
    assert result["diagnostic_verdict"] == "SUPPORTED"
    assert result["initial_analysis"]["defaulted_exceptions"] == ["refunds/R-4.3"]
    claim["conditions"].append({"var": "special", "op": "==", "value": True})
    result = diagnose_claim(snapshot, rules, claim, registry, {"item.category": "clearance"})
    assert result["diagnostic_verdict"] == "CONTRADICTED"


def test_required_customer_segment_is_a_condition_not_a_default(inputs):
    snapshot, rules, registry, claim = inputs
    rules["ontology"]["plan"] = {"type": "enum", "values": ["basic", "premium"]}
    rules["rules"][0]["applies_to"] = {"plan": ["premium"]}
    registry["segments"] = [{"rule_id": "refunds/R-4.2", "variable": "plan"}]
    claim["conditions"] += rules["rules"][0]["conditions"][1:]
    result = diagnose_claim(snapshot, rules, claim, registry)
    assert result["diagnostic_verdict"] == "CONDITION_OMITTED"
    assert result["open_or_unsatisfied_segments"] == registry["segments"]
    assert diagnose_claim(snapshot, rules, claim, registry, {"plan": "premium"})["diagnostic_verdict"] == "SUPPORTED"
    assert diagnose_claim(snapshot, rules, claim, registry, {"plan": "basic"})["diagnostic_verdict"] == "CONTRADICTED"
    claim["conditions"].append({"var": "plan", "op": "==", "value": "premium"})
    assert diagnose_claim(snapshot, rules, claim, registry)["diagnostic_verdict"] == "SUPPORTED"
    registry["segments"].append(dict(registry["segments"][0]))
    with pytest.raises(ValueError, match="segment"):
        diagnose_claim(snapshot, rules, claim, registry)


def test_required_fact_alternatives_preserve_distinct_permission_paths(inputs):
    snapshot, rules, registry, claim = inputs
    rules["ontology"]["plan"] = {"type": "enum", "values": ["basic", "premium", "guest"]}
    basic = rules["rules"][0]
    basic["exceptions"] = []
    basic["applies_to"] = {"plan": ["basic"]}
    premium = deepcopy(basic)
    premium["rule_id"] = "refunds/premium"
    premium["applies_to"] = {"plan": ["premium"]}
    premium["conditions"][0]["value"] = 30
    rules["rules"] = [basic, premium]
    registry["alternatives"] = [
        {"conditions": [], "segments": [{"rule_id": basic["rule_id"], "variable": "plan"}]},
        {"conditions": [], "segments": [{"rule_id": premium["rule_id"], "variable": "plan"}]},
    ]
    claim["conditions"] += basic["conditions"][1:]
    omitted = diagnose_claim(snapshot, rules, claim, registry)
    assert omitted["diagnostic_verdict"] == "CONDITION_OMITTED"
    assert omitted["required_alternatives_open_or_unsatisfied"] is True
    assert omitted["conditioned_analysis"]["status"] == "ALWAYS_ALLOWED"
    claim["conditions"][0]["value"] = 30
    contradicted = diagnose_claim(snapshot, rules, claim, registry)
    assert contradicted["diagnostic_verdict"] == "CONTRADICTED"
    witness = contradicted["conditioned_analysis"]["denied_example"]["facts"]
    assert witness["plan"] == "basic" and 14 < witness["days_since_delivery"] <= 30
    assert diagnose_claim(snapshot, rules, claim, registry, {"plan": "premium"})["diagnostic_verdict"] == "SUPPORTED"
    assert diagnose_claim(snapshot, rules, claim, registry, {"plan": "guest"})["diagnostic_verdict"] == "CONTRADICTED"
    registry["alternatives"].append({"conditions": [], "segments": []})
    with pytest.raises(ValueError, match="alternative"):
        diagnose_claim(snapshot, rules, claim, registry)


def test_invalid_or_uncertain_inputs_abstain_or_fail(inputs, monkeypatch):
    snapshot, rules, registry, claim = inputs
    assert diagnose_claim(snapshot, rules, claim, registry, {"days_since_delivery": 20})["diagnostic_verdict"] == "ABSTAIN"
    registry["conditions"].append(dict(registry["conditions"][0]))
    with pytest.raises(ValueError, match="uniquely"):
        diagnose_claim(snapshot, rules, claim, registry)
    registry["conditions"].pop()
    rules["rules"][0]["overridden_by"] = ["refunds/R-4.3"]
    assert diagnose_claim(snapshot, rules, claim, registry)["diagnostic_verdict"] == "CONDITION_OMITTED"
    monkeypatch.setattr(SymbolicPolicy, "check", lambda self, *args: (z3.unknown, None))
    assert diagnose_claim(snapshot, rules, claim, registry)["diagnostic_verdict"] == "ABSTAIN"


def test_required_fact_conflict_returns_deletion_minimal_clause_core(inputs, tmp_path):
    snapshot, rules, registry, claim = inputs
    rules["ontology"]["switch"] = {"type": "boolean"}
    permission = rules["rules"][0]
    conflicting_true = deepcopy(permission)
    conflicting_true.update({"rule_id": "refunds/R-true", "conditions": [
        {"var": "switch", "op": "==", "value": True}], "exceptions": []})
    conflicting_false = deepcopy(permission)
    conflicting_false.update({"rule_id": "refunds/R-false", "conditions": [
        {"var": "switch", "op": "==", "value": False}], "exceptions": []})
    redundant = deepcopy(permission)
    redundant.update({"rule_id": "refunds/R-redundant", "conditions": [
        {"var": "days_since_delivery", "op": "<=", "value": 14,
         "unit": "calendar_day", "anchor": "delivery"}], "exceptions": []})
    rules["rules"] = [conflicting_true, conflicting_false, redundant]
    registry["conditions"] = [
        {"rule_id": "refunds/R-true", "condition_index": 0},
        {"rule_id": "refunds/R-false", "condition_index": 0},
        {"rule_id": "refunds/R-redundant", "condition_index": 0},
    ]

    result = diagnose_claim(snapshot, rules, claim, registry)

    assert result["diagnostic_verdict"] == "ABSTAIN"
    assert result["conflict_core"]["method"] == "deletion_minimization"
    assert result["conflict_core"]["minimality_proven"] is True
    assert result["conflict_core"]["ontology_constraints_included"] is True
    assert [item["reference"]["rule_id"] for item in result["conflict_core"]["items"]] == [
        "refunds/R-true", "refunds/R-false",
    ]
    assert result["conflict_core"]["source_clauses"] == [rules["rules"][0]["source"][0]["clause"]]
    payload = {"snapshot": snapshot, "rules": rules, "claim": claim, "registry": registry}
    response = TestClient(api).post("/v1/claim-diagnostic", json=payload)
    assert response.status_code == 200
    assert response.json() == result
    paths = {}
    for name, value in payload.items():
        paths[name] = tmp_path / f"conflict-{name}.json"
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    cli_result = CliRunner().invoke(cli, ["diagnose-claim", str(paths["rules"]), "--snapshot", str(paths["snapshot"]),
                                          "--claim", str(paths["claim"]), "--registry", str(paths["registry"])])
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.stdout) == result


def test_cli_and_api_match(inputs, tmp_path):
    snapshot, rules, registry, claim = inputs
    registry["alternatives"] = [{"conditions": [{"rule_id": "refunds/R-4.2", "condition_index": 1}], "segments": []}]
    expected = diagnose_claim(snapshot, rules, claim, registry)
    payload = {"snapshot": snapshot, "rules": rules, "claim": claim, "registry": registry}
    response = TestClient(api).post("/v1/claim-diagnostic", json=payload)
    assert response.status_code == 200
    assert response.json() == expected
    paths = {}
    for name, value in payload.items():
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    response = CliRunner().invoke(cli, ["diagnose-claim", str(paths["rules"]), "--snapshot", str(paths["snapshot"]),
                                       "--claim", str(paths["claim"]), "--registry", str(paths["registry"])])
    assert response.exit_code == 0, response.output
    assert json.loads(response.stdout) == expected
