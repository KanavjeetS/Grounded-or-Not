import json
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

import pytest
import rfc8785
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app
from grounded.review_agreement import adjudicate_reviews, compare_reviews, verify_adjudication_artifact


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
    assert result["disagreements"] == [{"case_id": "case", "claim_id": "c2", "claim_sha256": f"{2:064x}",
                                        "left": "SUPPORTED", "right": "CONTRADICTED"}]
    assert result["confusion"]["SUPPORTED"]["CONTRADICTED"] == 1


def test_reviewer_rationales_and_policy_citations_survive_comparison_and_adjudication():
    left = labels("reviewer-a", ["SUPPORTED"])
    right = labels("reviewer-b", ["CONTRADICTED"])
    left["labels"][0].update(rationale="The clause allows returns when unused.", policy_citations=["§2.1", "§2.2"])
    right["labels"][0].update(rationale="This answer conflicts with the final-sale exception.", policy_citations=["§4.3"])
    agreement = compare_reviews(left, right)
    assert agreement["disagreements"][0]["left_rationale"] == "The clause allows returns when unused."
    assert agreement["disagreements"][0]["right_policy_citations"] == ["§4.3"]
    decisions = [{"case_id": "case", "claim_id": "c1", "claim_sha256": f"{1:064x}",
                  "label": "CONTRADICTED", "rationale": "Clause 4.3 controls for final-sale items."}]
    artifact = adjudicate_reviews(left, right, "adjudicator-c", decisions)
    annotations = artifact["reviewed_claims"][0]["reviewer_annotations"]
    assert annotations["reviewer-a"]["policy_citations"] == ["§2.1", "§2.2"]
    assert annotations["reviewer-b"]["rationale"] == right["labels"][0]["rationale"]
    assert verify_adjudication_artifact(artifact)["valid"] is True

    malformed = labels("reviewer-c", ["SUPPORTED"])
    malformed["labels"][0]["policy_citations"] = ["§2.1", "§2.1"]
    with pytest.raises(ValueError, match="Policy citations"):
        compare_reviews(malformed, labels("reviewer-d", ["SUPPORTED"]))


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


def test_adjudication_requires_complete_coverage_and_records_consensus_and_decision():
    left = labels("reviewer-a", ["SUPPORTED", "ABSTAIN"])
    right = labels("reviewer-b", ["SUPPORTED", "CONTRADICTED"])
    decision = {"case_id": "case", "claim_id": "c2", "claim_sha256": f"{2:064x}",
                "label": "CONDITION_OMITTED", "rationale": "The answer omitted an explicit eligibility condition."}

    result = adjudicate_reviews(left, right, "adjudicator-c", [decision])

    assert result["reviewer_ids"] == ["reviewer-a", "reviewer-b"]
    assert result["adjudicator_id"] == "adjudicator-c"
    assert result["coverage_complete"] is True
    assert [item["label"] for item in result["final_labels"]] == ["SUPPORTED", "CONDITION_OMITTED"]
    assert [item["resolution"] for item in result["reviewed_claims"]] == ["reviewer_consensus", "adjudicated"]
    assert result["adjudications"][0]["rationale"] == decision["rationale"]
    assert result["artifact_sha256"].startswith("sha256:")
    assert adjudicate_reviews(left, right, "adjudicator-c", [decision]) == result

    with pytest.raises(ValueError, match="complete paired"):
        adjudicate_reviews(left, {**right, "labels": right["labels"][:1]}, "adjudicator-c", [decision])
    with pytest.raises(ValueError, match="distinct from both reviewers"):
        adjudicate_reviews(left, right, "reviewer-a", [decision])
    with pytest.raises(ValueError, match="cover every disagreement"):
        adjudicate_reviews(left, right, "adjudicator-c", [])
    with pytest.raises(ValueError, match="Claim digest differs"):
        adjudicate_reviews(left, right, "adjudicator-c", [{**decision, "claim_sha256": "f" * 64}])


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


def test_adjudication_api_and_cli_write_the_same_immutable_artifact(tmp_path):
    left = labels("reviewer-a", ["SUPPORTED", "ABSTAIN"])
    right = labels("reviewer-b", ["SUPPORTED", "CONTRADICTED"])
    decisions = [{"case_id": "case", "claim_id": "c2", "claim_sha256": f"{2:064x}",
                  "label": "CONDITION_OMITTED", "rationale": "The answer omitted a required condition."}]
    expected = adjudicate_reviews(left, right, "adjudicator-c", decisions)
    response = TestClient(api).post("/v1/review-adjudication", json={
        "left": left, "right": right, "adjudicator_id": "adjudicator-c", "decisions": decisions,
    })
    assert response.status_code == 200
    assert response.json() == expected

    paths = {name: tmp_path / f"{name}.json" for name in ("left", "right", "decisions")}
    for name, value in (("left", left), ("right", right), ("decisions", decisions)):
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    output = tmp_path / "adjudicated.json"
    cli = CliRunner().invoke(app, ["adjudicate-reviews", str(paths["left"]), str(paths["right"]),
                                   "--decisions", str(paths["decisions"]), "--adjudicator-id", "adjudicator-c",
                                   "--out", str(output)])
    assert cli.exit_code == 0, cli.output
    assert json.loads(output.read_text(encoding="utf-8")) == expected
    assert json.loads(cli.stdout) == {"artifact_sha256": expected["artifact_sha256"],
                                      "reviewed_claims": 2, "adjudicated_claims": 1}
    before = output.read_bytes()
    duplicate = CliRunner().invoke(app, ["adjudicate-reviews", str(paths["left"]), str(paths["right"]),
                                         "--decisions", str(paths["decisions"]), "--adjudicator-id", "adjudicator-c",
                                         "--out", str(output)])
    assert duplicate.exit_code == 2
    assert output.read_bytes() == before


def test_adjudication_artifact_integrity_is_verifiable_across_cli_and_api(tmp_path):
    left = labels("reviewer-a", ["SUPPORTED", "ABSTAIN"])
    right = labels("reviewer-b", ["SUPPORTED", "CONTRADICTED"])
    decision = {"case_id": "case", "claim_id": "c2", "claim_sha256": f"{2:064x}",
                "label": "CONDITION_OMITTED", "rationale": "An eligibility condition is missing."}
    artifact = adjudicate_reviews(left, right, "adjudicator-c", [decision])
    expected = {"schema_version": "1.0", "valid": True, "artifact_sha256": artifact["artifact_sha256"],
                "reviewed_claims": 2, "adjudicated_claims": 1, "authenticity_verified": False}
    assert verify_adjudication_artifact(artifact) == expected
    assert TestClient(api).post("/v1/review-adjudication/verify", json={"artifact": artifact}).json() == expected

    path = tmp_path / "adjudicated.json"
    path.write_text(json.dumps(artifact), encoding="utf-8")
    cli = CliRunner().invoke(app, ["verify-adjudication", str(path)])
    assert cli.exit_code == 0 and json.loads(cli.stdout) == expected

    modified = {**artifact, "adjudicator_id": "changed"}
    with pytest.raises(ValueError, match="integrity check failed"):
        verify_adjudication_artifact(modified)
    response = TestClient(api).post("/v1/review-adjudication/verify", json={"artifact": modified})
    assert response.status_code == 422
    path.write_text(json.dumps(modified), encoding="utf-8")
    cli = CliRunner().invoke(app, ["verify-adjudication", str(path)])
    assert cli.exit_code == 2


def test_adjudication_artifact_schema_and_cross_field_consistency():
    left = labels("reviewer-a", ["SUPPORTED", "ABSTAIN"])
    right = labels("reviewer-b", ["SUPPORTED", "CONTRADICTED"])
    decision = {"case_id": "case", "claim_id": "c2", "claim_sha256": f"{2:064x}",
                "label": "CONDITION_OMITTED", "rationale": "An eligibility condition is missing."}
    artifact = adjudicate_reviews(left, right, "adjudicator-c", [decision])
    schema = json.loads(files("grounded").joinpath("review-adjudication.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(artifact)
    assert json.loads(Path("schemas/review-adjudication.schema.json").read_text(encoding="utf-8")) == schema

    forged = json.loads(json.dumps(artifact))
    forged["reviewed_claims"][0]["final_label"] = "ABSTAIN"
    forged["final_labels"][0]["label"] = "ABSTAIN"
    unhashed = {key: value for key, value in forged.items() if key != "artifact_sha256"}
    forged["artifact_sha256"] = "sha256:" + sha256(rfc8785.dumps(unhashed)).hexdigest()
    with pytest.raises(ValueError, match="consensus label disagrees"):
        verify_adjudication_artifact(forged)
