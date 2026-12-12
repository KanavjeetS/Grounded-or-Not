import json
from hashlib import sha256
from importlib.resources import files
from pathlib import Path

import pytest
import rfc8785
from jsonschema import Draft202012Validator
from typer.testing import CliRunner
import yaml

from grounded.cli import app
from grounded.evaluation import evaluate_gates, evaluate_suite
from grounded.review_agreement import adjudicate_reviews
from grounded.review_dataset import build_claim_evaluation_suite, inspect_review_dataset, validate_evaluation_splits


def fixture_data():
    dataset = {"schema_version": "1.0", "policy": "Refund policy", "split": "held_out", "claims": [
        {"case_id": "case-1", "claim_id": "claim-1", "claim_text": "No refund.",
         "answer": "No refund. We can help.", "answer_span": [0, 10], "question": "Can I get a refund?", "domain": "refunds", "source_group_id": "episode-held"},
        {"case_id": "case-1", "claim_id": "claim-2", "claim_text": "We can help.",
         "answer": "No refund. We can help.", "answer_span": [11, 23], "question": "Can I get a refund?", "domain": "refunds", "source_group_id": "episode-held"},
    ]}
    dataset_bytes = (json.dumps(dataset, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    digest = "sha256:" + sha256(dataset_bytes).hexdigest()
    hashes = [sha256(item["claim_text"].encode()).hexdigest() for item in dataset["claims"]]
    left = {"schema_version": "1.0", "dataset_id": digest, "reviewer_id": "reviewer-a", "labels": [
        {"case_id": "case-1", "claim_id": f"claim-{i}", "claim_sha256": hashes[i - 1], "label": label}
        for i, label in enumerate(["CONTRADICTED", "NOT_CHECKWORTHY"], 1)]}
    right = {**left, "reviewer_id": "reviewer-b", "labels": [dict(item) for item in left["labels"]]}
    artifact = adjudicate_reviews(left, right, "adjudicator-c", [])
    return dataset, dataset_bytes, artifact


def split_fixture(split, case_id, source_group_id=None):
    dataset, _, _ = fixture_data()
    dataset["split"] = split
    for item in dataset["claims"]:
        item["case_id"] = case_id
        if source_group_id is not None:
            item["source_group_id"] = source_group_id
        else:
            item.pop("source_group_id", None)
    return (json.dumps(dataset, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def test_frozen_review_dataset_schema_is_valid_and_shared_with_package():
    schema = json.loads(files("grounded").joinpath("review-dataset.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    dataset, _, _ = fixture_data()
    Draft202012Validator(schema).validate(dataset)
    assert json.loads(Path("schemas/review-dataset.schema.json").read_text(encoding="utf-8")) == schema


def test_compile_adjudicated_labels_into_claim_only_suite_without_answer_gold():
    _, dataset_bytes, artifact = fixture_data()
    suite = build_claim_evaluation_suite(dataset_bytes, artifact, name="Frozen refund review")
    assert suite["label_provenance"]["answer_labels_included"] is False
    assert suite["label_provenance"]["split"] == "held_out"
    assert suite["cases"] == [{
        "id": "case-1", "answer": "No refund. We can help.", "expected_claims": [
            {"answer_span": [0, 10], "verdict": "CONTRADICTED"},
            {"answer_span": [11, 23], "verdict": "NOT_CHECKWORTHY"},
        ], "claim_annotations_complete": True, "question": "Can I get a refund?", "domain": "refunds",
    }]


def test_claim_only_evaluation_omits_answer_metrics_and_keeps_claim_metrics(monkeypatch):
    _, dataset_bytes, artifact = fixture_data()
    suite = build_claim_evaluation_suite(dataset_bytes, artifact, name="claims-only")
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": "NEEDS_REVIEW", "claims": [
            {"answer_span": [0, 10], "verdict": "CONTRADICTED"},
            {"answer_span": [11, 23], "verdict": "NOT_CHECKWORTHY"},
        ], "missing_required_facts": [],
    })
    result = evaluate_suite(suite)
    assert result["label_provenance"] == suite["label_provenance"]
    assert result["suite_sha256"] == sha256(rfc8785.dumps(suite)).hexdigest()
    assert result["verifier_pipeline"]
    assert result["metrics"]["evaluated_answers"] == 0
    assert result["confusion"]["GROUNDED"]["NEEDS_REVIEW"] == 0
    assert result["claim_metrics"]["claim_label_accuracy"] == 1
    assert result["cases"][0]["evaluation_scope"] == "claims_only"


def test_compiler_rejects_duplicate_exact_spans_and_oversized_datasets():
    dataset, _, _ = fixture_data()
    dataset["claims"][1] = {**dataset["claims"][0], "claim_id": "claim-2"}
    dataset_bytes = (json.dumps(dataset, separators=(",", ":")) + "\n").encode()
    digest = "sha256:" + sha256(dataset_bytes).hexdigest()
    label_rows = [{"case_id": "case-1", "claim_id": item["claim_id"],
                   "claim_sha256": sha256(item["claim_text"].encode()).hexdigest(), "label": "CONTRADICTED"}
                  for item in dataset["claims"]]
    left = {"schema_version": "1.0", "dataset_id": digest, "reviewer_id": "reviewer-a", "labels": label_rows}
    right = {**left, "reviewer_id": "reviewer-b", "labels": [dict(item) for item in label_rows]}
    artifact = adjudicate_reviews(left, right, "adjudicator-c", [])
    with pytest.raises(ValueError, match="Duplicate exact answer_span"):
        build_claim_evaluation_suite(dataset_bytes, artifact, name="duplicate-span")
    with pytest.raises(ValueError, match="20 MB or smaller"):
        build_claim_evaluation_suite(b" " * (20 * 1024 * 1024 + 1), artifact, name="oversized")


def test_compiler_requires_split_assignment_before_annotation():
    dataset, _, artifact = fixture_data()
    del dataset["split"]
    dataset_bytes = (json.dumps(dataset, separators=(",", ":")) + "\n").encode()
    with pytest.raises(ValueError, match="declare split"):
        build_claim_evaluation_suite(dataset_bytes, artifact, name="unassigned-split")


def test_compiler_rejects_policy_citations_absent_from_frozen_policy():
    _, dataset_bytes, artifact = fixture_data()
    artifact["reviewed_claims"][0]["reviewer_annotations"] = {
        "reviewer-a": {"policy_citations": ["§999"]}, "reviewer-b": {},
    }
    import rfc8785
    artifact["artifact_sha256"] = "sha256:" + sha256(rfc8785.dumps(
        {key: value for key, value in artifact.items() if key != "artifact_sha256"})).hexdigest()
    with pytest.raises(ValueError, match="citation is absent from the frozen policy"):
        build_claim_evaluation_suite(dataset_bytes, artifact, name="invalid-citation")


@pytest.mark.parametrize("mutation, message", [
    ("dataset_digest", "different exact dataset digest"),
    ("claim_text", "Claim text digest differs"),
    ("span", "exactly match its half-open answer_span"),
    ("coverage", "coverage differ"),
])
def test_compiler_rejects_mismatched_frozen_sources(mutation, message):
    dataset, dataset_bytes, artifact = fixture_data()
    if mutation == "dataset_digest":
        changed = json.loads(dataset_bytes)
        changed["policy"] = "A changed but structurally valid policy."
        dataset_bytes = (json.dumps(changed, separators=(",", ":")) + "\n").encode()
    elif mutation == "claim_text":
        dataset["claims"][0]["answer"] = "No refund! We can help."
        dataset["claims"][0]["claim_text"] = "No refund!"
        dataset["claims"][1]["answer"] = "No refund! We can help."
        dataset_bytes = (json.dumps(dataset, separators=(",", ":")) + "\n").encode()
        artifact["dataset_id"] = "sha256:" + sha256(dataset_bytes).hexdigest()
        import rfc8785
        unhashed = {key: value for key, value in artifact.items() if key != "artifact_sha256"}
        artifact["artifact_sha256"] = "sha256:" + sha256(rfc8785.dumps(unhashed)).hexdigest()
    elif mutation == "span":
        dataset["claims"][0]["answer_span"] = [0, 9]
        dataset_bytes = (json.dumps(dataset, separators=(",", ":")) + "\n").encode()
        # Re-bind the valid artifact to the changed frozen file to reach span validation.
        left, right = [], []
        digest = "sha256:" + sha256(dataset_bytes).hexdigest()
        for reviewer in ("reviewer-a", "reviewer-b"):
            labels = [{"case_id": "case-1", "claim_id": item["claim_id"],
                       "claim_sha256": sha256(item["claim_text"].encode()).hexdigest(),
                       "label": "CONTRADICTED" if index == 0 else "NOT_CHECKWORTHY"}
                      for index, item in enumerate(dataset["claims"])]
            (left if reviewer == "reviewer-a" else right).append({"schema_version": "1.0", "dataset_id": digest,
                 "reviewer_id": reviewer, "labels": labels})
        artifact = adjudicate_reviews(left[0], right[0], "adjudicator-c", [])
    elif mutation == "coverage":
        artifact["final_labels"].pop()
        artifact["reviewed_claims"].pop()
        import rfc8785
        artifact["artifact_sha256"] = "sha256:" + sha256(rfc8785.dumps({k: v for k, v in artifact.items() if k != "artifact_sha256"})).hexdigest()
    with pytest.raises(ValueError, match=message):
        build_claim_evaluation_suite(dataset_bytes, artifact, name="bad")


def test_compile_review_eval_cli_writes_suite_and_refuses_to_overwrite(tmp_path):
    _, dataset_bytes, artifact = fixture_data()
    dataset_path, artifact_path, out_path = [tmp_path / name for name in
        ("dataset.json", "adjudication.json", "suite.yaml")]
    dataset_path.write_bytes(dataset_bytes)
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    args = ["compile-review-eval", str(dataset_path), str(artifact_path),
            "--name", "claims-only", "--out", str(out_path)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    suite = yaml.safe_load(out_path.read_text(encoding="utf-8"))
    assert len(suite["cases"]) == 1 and suite["cases"][0].get("expected_answer") is None
    assert json.loads(result.stdout)["answer_labels_included"] is False
    assert json.loads(result.stdout)["split"] == "held_out"
    evaluated = CliRunner().invoke(app, ["eval", str(out_path), "--format", "json"])
    assert evaluated.exit_code == 10
    evaluation = json.loads(evaluated.stdout)
    assert evaluation["metrics"]["evaluated_answers"] == 0
    assert evaluation["claim_metrics"]["annotated_cases"] == 1
    assert CliRunner().invoke(app, args).exit_code == 2


def test_compile_review_eval_binds_strict_split_audit_and_rejects_leakage(tmp_path):
    _, dataset_bytes, artifact = fixture_data()
    dataset_path, artifact_path, out_path = [tmp_path / name for name in
        ("held.json", "adjudication.json", "audited.yaml")]
    dataset_path.write_bytes(dataset_bytes)
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    peers = [split_fixture("fitting", "fit-1", "episode-fit"),
             split_fixture("calibration", "cal-1", "episode-cal")]
    peer_paths = []
    for name, data in zip(("fitting.json", "calibration.json"), peers, strict=True):
        path = tmp_path / name
        path.write_bytes(data)
        peer_paths.append(path)
    args = ["compile-review-eval", str(dataset_path), str(artifact_path), "--name", "audited",
            "--out", str(out_path), "--split-dataset", str(peer_paths[0]),
            "--split-dataset", str(peer_paths[1])]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    suite = yaml.safe_load(out_path.read_text(encoding="utf-8"))
    audit = suite["label_provenance"]["split_audit"]
    assert audit["report"]["passed"] is True
    assert audit["report"]["split_cases"] == {"fitting": 1, "calibration": 1, "held_out": 1}
    assert json.loads(result.stdout)["split_audit_sha256"] == audit["sha256"]

    leaked = split_fixture("fitting", "fit-1", "episode-held")
    peer_paths[0].write_bytes(leaked)
    blocked = CliRunner().invoke(app, [*args[:-4], "--split-dataset", str(peer_paths[0]),
                                      "--split-dataset", str(peer_paths[1])])
    assert blocked.exit_code == 2
    assert "split audit failed" in blocked.output


def test_held_out_release_gate_requires_verified_bound_audit(monkeypatch):
    _, dataset_bytes, artifact = fixture_data()
    suite = build_claim_evaluation_suite(dataset_bytes, artifact, name="audited", split_datasets=[
        split_fixture("fitting", "fit-1", "episode-fit"),
        split_fixture("calibration", "cal-1", "episode-cal"),
    ])
    monkeypatch.setattr("grounded.evaluation.verify", lambda answer, policy, **options: {
        "answer_verdict": "NEEDS_REVIEW", "claims": [
            {"answer_span": [0, 10], "verdict": "CONTRADICTED"},
            {"answer_span": [11, 23], "verdict": "NOT_CHECKWORTHY"},
        ], "missing_required_facts": [],
    })
    result = evaluate_suite(suite)
    assert evaluate_gates(result, {"require_label_split": "held_out"})[0]["passed"] is True
    tampered = evaluate_suite(suite)
    tampered["label_provenance"]["split_audit"]["report"]["cross_split_source_groups"] = 1
    tampered_gate = evaluate_gates(tampered, {"require_label_split": "held_out"})[0]
    assert tampered_gate["passed"] is False
    del suite["label_provenance"]["split_audit"]
    missing = evaluate_suite(suite)
    gate = evaluate_gates(missing, {"require_label_split": "held_out"})[0]
    assert gate["passed"] is False
    assert "split audit" in gate["reason"]


def test_inspect_review_dataset_reports_contract_and_evaluation_readiness():
    _, dataset_bytes, _ = fixture_data()
    result = inspect_review_dataset(dataset_bytes, require_evaluation_ready=True)
    assert result == {
        "valid": True,
        "dataset_id": "sha256:" + sha256(dataset_bytes).hexdigest(),
        "claims": 2,
        "cases": 1,
        "split": "held_out",
        "evaluation_ready": True,
    }


def test_evaluation_split_audit_rejects_source_groups_shared_across_splits():
    result = validate_evaluation_splits([
        ("fitting", split_fixture("fitting", "fit-1", "opaque-episode-a")),
        ("held-out", split_fixture("held_out", "held-1", "opaque-episode-a")),
    ])

    assert result["valid"] is True
    assert result["leakage_free"] is False
    assert result["source_groups_complete"] is True
    assert result["cross_split_source_groups"] == 1
    assert result["passed"] is False
    assert "opaque-episode-a" not in json.dumps(result)


def test_evaluation_split_audit_accepts_distinct_groups_and_counts_splits():
    result = validate_evaluation_splits([
        ("fitting", split_fixture("fitting", "fit-1", "episode-fit")),
        ("calibration", split_fixture("calibration", "cal-1", "episode-cal")),
        ("held-out", split_fixture("held_out", "held-1", "episode-held")),
    ])

    assert result["leakage_free"] is True
    assert result["source_groups_complete"] is True
    assert result["split_cases"] == {"fitting": 1, "calibration": 1, "held_out": 1}
    assert result["passed"] is True


def test_evaluation_split_audit_fails_closed_on_unassigned_source_groups():
    datasets = [
        ("fitting", split_fixture("fitting", "fit-1")),
        ("held-out", split_fixture("held_out", "held-1")),
    ]

    strict = validate_evaluation_splits(datasets)
    permissive = validate_evaluation_splits(
        datasets, require_source_groups=False, require_all_splits=False,
    )

    assert strict["source_groups_complete"] is False
    assert strict["ungrouped_cases"] == 2
    assert strict["passed"] is False
    assert permissive["passed"] is True
    assert permissive["source_groups_complete"] is False


def test_evaluation_split_audit_requires_all_three_splits_by_default():
    result = validate_evaluation_splits([
        ("fitting", split_fixture("fitting", "fit-1", "episode-fit")),
        ("held-out", split_fixture("held_out", "held-1", "episode-held")),
    ])

    assert result["all_splits_present"] is False
    assert result["missing_splits"] == ["calibration"]
    assert result["passed"] is False


def test_validate_eval_splits_cli_returns_gate_failure_for_cross_split_group(tmp_path):
    fitting, held_out = tmp_path / "fitting.json", tmp_path / "held-out.json"
    fitting.write_bytes(split_fixture("fitting", "fit-1", "episode-shared"))
    held_out.write_bytes(split_fixture("held_out", "held-1", "episode-shared"))

    result = CliRunner().invoke(app, ["validate-eval-splits", str(fitting), str(held_out)])

    assert result.exit_code == 10
    assert json.loads(result.stdout)["cross_split_source_groups"] == 1


def test_validate_review_dataset_cli_accepts_legacy_labels_but_can_require_eval_ready(tmp_path):
    dataset, dataset_bytes, _ = fixture_data()
    del dataset["policy"], dataset["split"]
    for claim in dataset["claims"]:
        del claim["answer"], claim["answer_span"]
    path = tmp_path / "legacy-review.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")

    legacy = CliRunner().invoke(app, ["validate-review-dataset", str(path)])
    assert legacy.exit_code == 0, legacy.output
    summary = json.loads(legacy.stdout)
    assert summary["valid"] is True
    assert summary["evaluation_ready"] is False
    assert summary["claims"] == 2 and summary["cases"] == 1

    strict = CliRunner().invoke(app, ["validate-review-dataset", str(path), "--require-evaluation-ready"])
    assert strict.exit_code == 2
    assert "nonempty policy text" in strict.stderr


@pytest.mark.parametrize("mutation, expected_error", [
    ("invalid split", "is not one of"),
    ("answer span mismatch", "exactly match its half-open answer_span"),
    ("duplicate claim identity", "Duplicate frozen claim identity"),
    ("case-level inconsistency", "disagree on case-level question"),
])
def test_validate_review_dataset_cli_rejects_malformed_fields(tmp_path, mutation, expected_error):
    dataset, _, _ = fixture_data()
    if mutation == "invalid split":
        dataset["split"] = "validation"
    elif mutation == "answer span mismatch":
        dataset["claims"][0]["answer_span"] = [0, 9]
    elif mutation == "duplicate claim identity":
        dataset["claims"][1]["claim_id"] = dataset["claims"][0]["claim_id"]
    else:
        dataset["claims"][1]["question"] = "Different question?"
    path = tmp_path / "malformed-review.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")

    result = CliRunner().invoke(app, ["validate-review-dataset", str(path)])

    assert result.exit_code == 2
    assert expected_error in result.stderr
    assert "Traceback" not in result.stderr
