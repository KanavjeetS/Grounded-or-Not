import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app
from grounded.review_agreement import compare_reviews


def labels(reviewer, verdicts):
    return {"schema_version": "1.0", "dataset_id": "sha256:" + "a" * 64, "reviewer_id": reviewer,
            "labels": [{"case_id": "case", "claim_id": f"c{i}", "claim_sha256": f"{i:064x}", "label": verdict}
                       for i, verdict in enumerate(verdicts, 1)]}


def test_agreement_calculates_kappa_and_disagreements():
    left = labels("reviewer-a", ["SUPPORTED", "SUPPORTED", "CONTRADICTED", "CONTRADICTED"])
    right = labels("reviewer-b", ["SUPPORTED", "CONTRADICTED", "CONTRADICTED", "CONTRADICTED"])
    result = compare_reviews(left, right)
    assert result["paired_claims"] == 4 and result["coverage_complete"]
    assert result["observed_agreement"] == 0.75
    assert result["chance_agreement"] == 0.5
    assert result["cohen_kappa"] == 0.5
    assert result["disagreements"] == [{"case_id": "case", "claim_id": "c2", "left": "SUPPORTED", "right": "CONTRADICTED"}]
    assert result["confusion"]["SUPPORTED"]["CONTRADICTED"] == 1


def test_partial_and_degenerate_agreement_is_explicit():
    left = labels("a", ["SUPPORTED", "SUPPORTED"])
    right = labels("b", ["SUPPORTED"])
    result = compare_reviews(left, right)
    assert result["coverage_complete"] is False
    assert result["only_left"] == [{"case_id": "case", "claim_id": "c2"}]
    assert result["cohen_kappa"] is None
    right["labels"][0]["claim_id"] = "other"
    result = compare_reviews(left, right)
    assert result["paired_claims"] == 0 and result["observed_agreement"] is None


def test_rejects_mismatched_items_reviewers_and_duplicates():
    left, right = labels("a", ["SUPPORTED"]), labels("b", ["SUPPORTED"])
    right["labels"][0]["claim_sha256"] = "f" * 64
    with pytest.raises(ValueError, match="digest differs"):
        compare_reviews(left, right)
    right = labels("a", ["SUPPORTED"])
    with pytest.raises(ValueError, match="distinct"):
        compare_reviews(left, right)
    right = labels("b", ["SUPPORTED"])
    right["labels"].append(right["labels"][0])
    with pytest.raises(ValueError, match="only once"):
        compare_reviews(left, right)


def test_cli_and_api_return_the_same_comparison(tmp_path):
    left, right = labels("a", ["SUPPORTED", "ABSTAIN"]), labels("b", ["SUPPORTED", "CONTRADICTED"])
    left_path, right_path = tmp_path / "left.json", tmp_path / "right.json"
    left_path.write_text(json.dumps(left), encoding="utf-8")
    right_path.write_text(json.dumps(right), encoding="utf-8")
    cli = CliRunner().invoke(app, ["compare-reviews", str(left_path), str(right_path)])
    response = TestClient(api).post("/v1/review-agreement", json={"left": left, "right": right})
    assert cli.exit_code == 0 and response.status_code == 200
    assert json.loads(cli.stdout) == response.json()
    right["dataset_id"] = "sha256:" + "b" * 64
    assert TestClient(api).post("/v1/review-agreement", json={"left": left, "right": right}).status_code == 422
