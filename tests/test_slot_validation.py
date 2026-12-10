import json
from itertools import product

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app as cli
from grounded.slot_validation import compare_durations


def slot(value=14, comparator="<=", **changes):
    return {"variable": "days_since_delivery", "value": value, "unit": "calendar_day",
            "comparator": comparator, "anchor": "delivery", **changes}


def test_duration_containment_and_counterexamples():
    assert compare_durations(slot(14), slot(14))["status"] == "CONTAINED"
    assert compare_durations(slot(7), slot(14))["status"] == "CONTAINED"
    result = compare_durations(slot(30), slot(14))
    assert result["status"] == "COUNTEREXAMPLE"
    assert result["counterexample"] == {"value": 15, "unit": "calendar_day", "anchor": "delivery"}
    assert result["binding_verified"] is False
    assert compare_durations(slot(14, "<"), slot(14, "<="))["status"] == "CONTAINED"
    assert compare_durations(slot(14, "<="), slot(14, "<"))["counterexample"]["value"] == 14


def test_mismatch_unknown_and_empty_ranges_do_not_create_false_proofs():
    assert compare_durations(slot(anchor="purchase"), slot())["differences"] == ["anchor"]
    assert compare_durations(slot(unit="business_day"), slot())["status"] == "INCOMPARABLE"
    assert compare_durations(slot(variable="processing_days"), slot())["status"] == "INCOMPARABLE"
    assert compare_durations(slot(anchor=None), slot())["status"] == "INCOMPLETE"
    assert compare_durations(slot(comparator=None), slot())["status"] == "INCOMPLETE"
    assert compare_durations(slot(0, "<"), slot())["status"] == "INCONSISTENT_CLAIM"
    assert compare_durations(slot(), slot(0, "<"))["status"] == "INCONSISTENT_POLICY"
    for value in (True, -1, 1.5, 1_000_000_000_001):
        with pytest.raises(ValueError):
            compare_durations(slot(value), slot())


def test_closed_duration_ranges_compare_with_comparator_predicates():
    claim_range = {"variable": "days_since_delivery", "range": [5, 7], "unit": "calendar_day",
                   "comparator": None, "anchor": "delivery"}
    assert compare_durations(claim_range, slot(14))["status"] == "CONTAINED"
    assert compare_durations({**claim_range, "anchor": None}, slot())["status"] == "INCOMPLETE"
    result = compare_durations({**claim_range, "range": [5, 30]}, slot(14))
    assert result["status"] == "COUNTEREXAMPLE"
    assert result["counterexample"] == {"value": 15, "unit": "calendar_day", "anchor": "delivery"}
    policy_range = {**claim_range, "range": [5, 14]}
    assert compare_durations(slot(14), policy_range)["status"] == "COUNTEREXAMPLE"
    assert compare_durations(claim_range, policy_range)["status"] == "CONTAINED"


@pytest.mark.parametrize("changes", [
    {"range": [7, 5]}, {"range": [True, 5]}, {"range": [0, 1_000_000_000_001]},
    {"range": [5]}, {"range": [5, 7], "comparator": "<="},
    {"range": [5, 7], "value": 6},
])
def test_invalid_closed_duration_predicates_are_rejected(changes):
    claim = {"variable": "days_since_delivery", "range": [5, 7], "unit": "calendar_day",
             "comparator": None, "anchor": "delivery"}
    with pytest.raises(ValueError):
        compare_durations({**claim, **changes}, slot())


def test_all_comparators_against_independent_finite_domain():
    operators = {"<": lambda x, n: x < n, "<=": lambda x, n: x <= n,
                 ">": lambda x, n: x > n, ">=": lambda x, n: x >= n, "==": lambda x, n: x == n}
    for claim_op, policy_op, claim_value, policy_value in product(operators, operators, range(6), range(6)):
        claim_values = {x for x in range(30) if operators[claim_op](x, claim_value)}
        policy_values = {x for x in range(30) if operators[policy_op](x, policy_value)}
        result = compare_durations(slot(claim_value, claim_op), slot(policy_value, policy_op))
        expected = ("INCONSISTENT_CLAIM" if not claim_values else "INCONSISTENT_POLICY" if not policy_values else
                    "CONTAINED" if claim_values <= policy_values else "COUNTEREXAMPLE")
        assert result["status"] == expected
        if expected == "COUNTEREXAMPLE":
            witness = result["counterexample"]["value"]
            assert operators[claim_op](witness, claim_value) and not operators[policy_op](witness, policy_value)


def test_scalar_and_closed_interval_relations_match_independent_domain():
    operators = {"<": lambda x, n: x < n, "<=": lambda x, n: x <= n,
                 ">": lambda x, n: x > n, ">=": lambda x, n: x >= n,
                 "==": lambda x, n: x == n}

    def values(predicate):
        if "range" in predicate:
            low, high = predicate["range"]
            return {value for value in range(12) if low <= value <= high}
        return {value for value in range(12) if operators[predicate["comparator"]](value, predicate["value"])}

    ranges = [
        {"variable": "days_since_delivery", "range": [low, high], "unit": "calendar_day",
         "comparator": None, "anchor": "delivery"}
        for low in range(6) for high in range(low, 6)
    ]
    scalars = [slot(value, operator) for value in range(6) for operator in operators]
    for claim in ranges + scalars:
        for policy in ranges + scalars:
            claim_values, policy_values = values(claim), values(policy)
            result = compare_durations(claim, policy)
            expected = ("INCONSISTENT_CLAIM" if not claim_values else
                        "INCONSISTENT_POLICY" if not policy_values else
                        "CONTAINED" if claim_values <= policy_values else "COUNTEREXAMPLE")
            assert result["status"] == expected
            if expected == "COUNTEREXAMPLE":
                witness = result["counterexample"]["value"]
                assert witness in claim_values and witness not in policy_values


def test_duration_comparison_cli_api_parity(tmp_path):
    claim, policy = slot(30), slot(14)
    expected = compare_durations(claim, policy)
    response = TestClient(api).post("/v1/duration-comparison", json={"claim": claim, "policy": policy})
    assert response.status_code == 200 and response.json() == expected
    paths = [tmp_path / "claim.json", tmp_path / "policy.json"]
    for path, value in zip(paths, (claim, policy)):
        path.write_text(json.dumps(value), encoding="utf-8")
    result = CliRunner().invoke(cli, ["compare-duration", "--claim", str(paths[0]), "--policy", str(paths[1])])
    assert result.exit_code == 0 and json.loads(result.stdout) == expected
    assert TestClient(api).post("/v1/duration-comparison", json={"claim": slot(True), "policy": policy}).status_code == 422


def test_closed_duration_range_works_through_cli_and_api(tmp_path):
    claim = {"variable": "days_since_delivery", "range": [5, 30], "unit": "calendar_day",
             "comparator": None, "anchor": "delivery"}
    policy = slot(14)
    expected = compare_durations(claim, policy)
    response = TestClient(api).post("/v1/duration-comparison", json={"claim": claim, "policy": policy})
    assert response.status_code == 200 and response.json() == expected

    claim_path, policy_path = tmp_path / "claim.json", tmp_path / "policy.json"
    claim_path.write_text(json.dumps(claim), encoding="utf-8")
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    result = CliRunner().invoke(cli, ["compare-duration", "--claim", str(claim_path), "--policy", str(policy_path)])
    assert result.exit_code == 0 and json.loads(result.stdout) == expected
    openapi = TestClient(api).get("/openapi.json").json()
    request_schema = openapi["components"]["schemas"]["DurationComparisonRequest"]["properties"]
    assert {item["$ref"].rsplit("/", 1)[-1] for item in request_schema["claim"]["anyOf"]} == {
        "ScalarDurationPredicate", "RangeDurationPredicate",
    }
    range_schema = openapi["components"]["schemas"]["RangeDurationPredicate"]["properties"]["range"]
    assert range_schema["description"] == "Ordered inclusive minimum and maximum whole-day values."
    assert all(item["minimum"] == 0 and item["maximum"] == 1_000_000_000_000
               for item in range_schema["prefixItems"])
    response_schema_ref = openapi["paths"]["/v1/duration-comparison"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    response_schema = openapi["components"]["schemas"][response_schema_ref.rsplit("/", 1)[-1]]
    assert set(response_schema["properties"]["status"]["enum"]) == {
        "CONTAINED", "COUNTEREXAMPLE", "INCOMPARABLE", "INCOMPLETE", "INCONSISTENT_CLAIM", "INCONSISTENT_POLICY",
    }
    assert TestClient(api).post("/v1/duration-comparison", json={
        "claim": {**claim, "range": [30, 5]}, "policy": policy,
    }).status_code == 422
    incomplete = TestClient(api).post("/v1/duration-comparison", json={
        "claim": {**claim, "anchor": None}, "policy": policy,
    })
    assert incomplete.status_code == 200 and incomplete.json()["status"] == "INCOMPLETE"


def test_api_accepts_counterexample_one_day_above_maximum_input():
    maximum = 1_000_000_000_000
    claim, policy = slot(maximum, ">"), slot(maximum, "<=")
    response = TestClient(api).post("/v1/duration-comparison", json={"claim": claim, "policy": policy})
    assert response.status_code == 200
    assert response.json()["counterexample"]["value"] == maximum + 1
