from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.action_reasoning import analyze_action
from grounded.api import app as api
from grounded.cli import app as cli
from grounded.policy import compile_text_policies


@pytest.fixture
def refund_policy():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = json.loads((base / "rules.json").read_text(encoding="utf-8"))
    return snapshot, rules


def analyze(snapshot, rules, context=None, as_of=None):
    return analyze_action(snapshot, rules, "customer", "receive_refund", "item", context, as_of)


def test_action_analysis_finds_permission_and_exception(refund_policy):
    snapshot, rules = refund_policy
    context = {"days_since_delivery": 3, "item.condition": "unused", "item.packaging": "original", "item.category": "regular"}
    allowed = analyze(snapshot, rules, context)
    assert allowed["status"] == "ALWAYS_ALLOWED"
    assert allowed["allowed_example"]["matching_rules"] == ["refunds/R-4.2"]
    assert allowed["denied_example"] is None
    context["item.category"] = "clearance"
    denied = analyze(snapshot, rules, context)
    assert denied["status"] == "ALWAYS_DENIED"
    assert denied["denied_example"]["blocking_exceptions"] == ["refunds/R-4.3"]
    for source in denied["sources"]:
        document = next(doc for doc in snapshot["documents"] if doc["document_id"] == source["document"])
        assert document["text"][slice(*source["chars"])] == source["text"]


def test_unknown_context_produces_examples_for_both_outcomes(refund_policy):
    snapshot, rules = refund_policy
    result = analyze(snapshot, rules)
    assert result["status"] == "DEPENDS_ON_CONTEXT"
    assert result["allowed_example"] is not None
    assert result["denied_example"] is not None
    assert result["allowed_example"]["facts"]["days_since_delivery"] >= 0
    assert result["denied_example"]["facts"]["days_since_delivery"] >= 0
    assert result["snapshot_status"] == "draft"
    assert result["analysis_scope"] == "supplied_rules"
    assert result["coverage_verified"] is False
    assert result == analyze(snapshot, rules)
    assert analyze(snapshot, rules, {"days_since_delivery": 20})["status"] == "ALWAYS_DENIED"
    with pytest.raises(ValueError, match="bounds"):
        analyze(snapshot, rules, {"days_since_delivery": -1})


def test_unlinked_overlap_is_ambiguous_instead_of_silently_resolved(refund_policy):
    snapshot, rules = refund_policy
    rules["rules"][0]["exceptions"] = []
    result = analyze(snapshot, rules)
    assert result["status"] == "AMBIGUOUS"
    assert result["conflicting_rules"] == ["refunds/R-4.2", "refunds/R-4.3"]
    assert result["example"]["facts"]["item.category"] in {"clearance", "final_sale"}


def test_nested_exceptions_compose_recursively(refund_policy):
    snapshot, rules = refund_policy
    permission, prohibition = rules["rules"]
    permission["conditions"] = []
    prohibition["exceptions"] = ["refunds/R-4.4"]
    rules["ontology"]["item.defective"] = {"type": "boolean"}
    nested_permission = deepcopy(permission)
    nested_permission.update({
        "rule_id": "refunds/R-4.4",
        "conditions": [{"var": "item.defective", "op": "==", "value": True}],
        "exceptions": [],
        "overridden_by": [],
    })
    rules["rules"].append(nested_permission)

    assert analyze(snapshot, rules, {"item.category": "clearance", "item.defective": False})["status"] == "ALWAYS_DENIED"
    allowed = analyze(snapshot, rules, {"item.category": "clearance", "item.defective": True})
    assert allowed["status"] == "ALWAYS_ALLOWED"
    assert allowed["exception_tree_depth"] == 2
    assert allowed["allowed_example"]["matching_rules"] == ["refunds/R-4.2", "refunds/R-4.4"]
    assert analyze(snapshot, rules)["status"] == "DEPENDS_ON_CONTEXT"


def test_exception_cycles_fail_closed(refund_policy):
    snapshot, rules = refund_policy
    permission, prohibition = rules["rules"]
    permission["conditions"] = []
    prohibition["exceptions"] = [permission["rule_id"]]
    result = analyze(snapshot, rules)
    assert result["status"] == "UNSUPPORTED_RULESET"
    assert "cycle" in result["reason"]


def test_explicit_precedence_and_ungoverned_actions(refund_policy):
    snapshot, rules = refund_policy
    assert analyze_action(snapshot, rules, "customer", "repair", "item")["status"] == "UNGOVERNED"
    rules["rules"][0]["exceptions"] = []
    rules["rules"][0]["overridden_by"] = ["refunds/R-4.3"]
    result = analyze(snapshot, rules)
    assert result["status"] == "DEPENDS_ON_CONTEXT"
    assert result["rule_conflict_resolutions"][0]["resolution_basis"] == "EXPLICIT_OVERRIDE"
    with pytest.raises(ValueError, match="context"):
        analyze(snapshot, rules, {"days_since_delivery": True})


def test_rejected_rules_do_not_drive_policy_outcomes(refund_policy):
    snapshot, rules = refund_policy
    rules["rules"][1]["review"]["status"] = "rejected"
    result = analyze(snapshot, rules)
    assert result["status"] == "UNSUPPORTED_RULESET"
    assert "Rejected" in result["reason"]


def test_effective_dates_require_explicit_time(refund_policy):
    snapshot, rules = refund_policy
    rules["rules"][1]["effective"] = {"from": "2026-01-01", "to": "2027-01-01"}
    with pytest.raises(ValueError, match="as-of"):
        analyze(snapshot, rules)
    assert analyze(snapshot, rules, {"item.category": "clearance", "days_since_delivery": 3,
                                    "item.condition": "unused", "item.packaging": "original"}, "2027-01-01")["status"] == "ALWAYS_ALLOWED"


def test_api_and_cli_share_solver(refund_policy, tmp_path):
    snapshot, rules = refund_policy
    context = {"days_since_delivery": 3, "item.condition": "unused", "item.packaging": "original", "item.category": "clearance"}
    expected = analyze(snapshot, rules, context)
    payload = {"snapshot": snapshot, "rules": rules, "subject": "customer", "action": "receive_refund",
               "object": "item", "customer_context": context}
    client = TestClient(api)
    assert client.post("/v1/action-analysis", json=payload).json() == expected
    assert client.post("/v1/action-analysis", json={**payload, "customer_context": {"days_since_delivery": True}}).status_code == 422
    snapshot_file, rules_file, context_file = [tmp_path / name for name in ("snapshot.json", "rules.json", "context.json")]
    for path, value in ((snapshot_file, snapshot), (rules_file, rules), (context_file, context)):
        path.write_text(json.dumps(value), encoding="utf-8")
    response = CliRunner().invoke(cli, ["analyze-action", str(rules_file), "--snapshot", str(snapshot_file),
                                      "--subject", "customer", "--action", "receive_refund", "--object", "item",
                                      "--context", str(context_file)])
    assert response.exit_code == 0, response.output
    assert json.loads(response.stdout) == expected


def test_isolated_z3_contexts_support_concurrent_analysis(refund_policy):
    snapshot, rules = refund_policy
    baseline = analyze(snapshot, rules)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: analyze(snapshot, deepcopy(rules)), range(8)))
    assert results == [baseline] * len(results)


def test_solver_timeout_remains_unknown(refund_policy, monkeypatch):
    import z3
    from grounded.symbolic import SymbolicPolicy

    snapshot, rules = refund_policy
    monkeypatch.setattr(SymbolicPolicy, "check", lambda self, *constraints: (z3.unknown, None))
    assert analyze(snapshot, rules)["status"] == "UNKNOWN"


def test_unconditional_rules_and_exact_rational_values(refund_policy):
    snapshot, rules = refund_policy
    permission = rules["rules"][0]
    permission["conditions"] = []
    permission["exceptions"] = []
    rules["rules"] = [permission]
    rules["ontology"] = {}
    assert analyze(snapshot, rules)["status"] == "ALWAYS_ALLOWED"
    rules["ontology"] = {"amount": {"type": "number", "minimum": 0}}
    permission["conditions"] = [{"var": "amount", "op": ">", "value": 1.2}]
    result = analyze(snapshot, rules, {"amount": 1.5})
    assert result["status"] == "ALWAYS_ALLOWED"
    assert result["allowed_example"]["facts"]["amount"] == "3/2"


def test_typed_assumptions_find_a_deadline_counterexample(refund_policy):
    snapshot, rules = refund_policy
    context = {"item.condition": "unused", "item.packaging": "original", "item.category": "regular"}
    assumption = {"var": "days_since_delivery", "op": "<=", "value": 30,
                  "unit": "calendar_day", "anchor": "delivery"}
    result = analyze_action(snapshot, rules, "customer", "receive_refund", "item", context, assumptions=[assumption])
    assert result["status"] == "DEPENDS_ON_CONTEXT"
    assert result["assumptions"] == [assumption]
    assert 0 <= result["allowed_example"]["facts"]["days_since_delivery"] <= 14
    assert 14 < result["denied_example"]["facts"]["days_since_delivery"] <= 30
    assumption["value"] = 14
    assert analyze_action(snapshot, rules, "customer", "receive_refund", "item", context,
                          assumptions=[assumption])["status"] == "ALWAYS_ALLOWED"


def test_inconsistent_or_invalid_assumptions_are_never_vacuously_proved(refund_policy):
    snapshot, rules = refund_policy
    assumption = {"var": "days_since_delivery", "op": "<=", "value": 14,
                  "unit": "calendar_day", "anchor": "delivery"}
    result = analyze_action(snapshot, rules, "customer", "receive_refund", "item",
                            {"days_since_delivery": 20}, assumptions=[assumption])
    assert result["status"] == "INCONSISTENT_ASSUMPTIONS"
    unmodeled = analyze_action(snapshot, rules, "customer", "unmodeled_action", "item",
                               {"days_since_delivery": 20}, assumptions=[assumption])
    assert unmodeled["status"] == "INCONSISTENT_ASSUMPTIONS"
    opposite = {**assumption, "op": ">", "value": 14}
    result = analyze_action(snapshot, rules, "customer", "receive_refund", "item",
                            assumptions=[assumption, opposite])
    assert result["status"] == "INCONSISTENT_ASSUMPTIONS"
    for invalid in ([{**assumption, "value": True}], [{**assumption, "anchor": "purchase"}],
                    [{**assumption, "var": "unknown"}], [{**assumption, "op": "contains"}], {}):
        with pytest.raises(ValueError, match="Invalid assumptions"):
            analyze_action(snapshot, rules, "customer", "receive_refund", "item", assumptions=invalid)


def test_assumptions_match_across_cli_and_api(refund_policy, tmp_path):
    snapshot, rules = refund_policy
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    context = json.loads((base / "eligible-context.json").read_text(encoding="utf-8"))
    assumptions = json.loads((base / "claim-30-days.json").read_text(encoding="utf-8"))
    expected = analyze_action(snapshot, rules, "customer", "receive_refund", "item", context, assumptions=assumptions)
    payload = {"snapshot": snapshot, "rules": rules, "subject": "customer", "action": "receive_refund",
               "object": "item", "customer_context": context, "assumptions": assumptions}
    response = TestClient(api).post("/v1/action-analysis", json=payload)
    assert response.status_code == 200
    assert response.json() == expected
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(snapshot), encoding="utf-8")
    cli_result = CliRunner().invoke(cli, ["analyze-action", str(base / "rules.json"), "--snapshot", str(snapshot_file),
                                        "--subject", "customer", "--action", "receive_refund", "--object", "item",
                                        "--context", str(base / "eligible-context.json"),
                                        "--assumptions", str(base / "claim-30-days.json")])
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.stdout) == expected
