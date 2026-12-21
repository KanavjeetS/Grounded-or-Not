import json
from pathlib import Path

import pytest

from grounded.entailment import LEXICAL_THRESHOLDS, EntailmentScores, LexicalConsistencyBackend, StageThresholds
from grounded.entailment_eval import (
    _dataset_summary,
    calibrate,
    classification_metrics,
    clopper_pearson_upper,
    evaluate,
    label_from_verdicts,
    load_cases,
    main,
)

ROOT = Path(__file__).resolve().parents[1]
DEV = Path("eval/entailment/dev.jsonl")
TEST = Path("eval/entailment/test.jsonl")
CALIBRATION = Path("eval/entailment/calibration-lexical.json")
RESULTS = Path("eval/results/entailment-heldout-lexical.json")
SUITE = Path("eval/suites/refunds-canonical.yaml")


@pytest.fixture
def in_repo(monkeypatch):
    monkeypatch.chdir(ROOT)


def case(identifier, claim, label, excerpt="Final-sale items cannot be returned or refunded.", subtype="x"):
    return {"id": identifier, "split": "dev", "synthetic": True, "domain": "refunds", "excerpt_id": "e1",
            "policy_excerpt": excerpt, "claim": claim, "label": label, "subtype": subtype}


def write_cases(path, cases):
    path.write_text("".join(json.dumps(item) + "\n" for item in cases), encoding="utf-8")
    return path


def test_dataset_is_synthetic_sized_and_split_by_excerpt(in_repo):
    dev, test = load_cases(DEV), load_cases(TEST)
    assert len(dev) + len(test) >= 120
    assert {item["split"] for item in dev} == {"dev"} and {item["split"] for item in test} == {"test"}
    assert not {item["excerpt_id"] for item in dev} & {item["excerpt_id"] for item in test}
    for cases in (dev, test):
        assert {item["label"] for item in cases} == {"supported", "contradicted", "not_mentioned"}
        assert {item["domain"] for item in cases} == {"refunds", "shipping", "warranty", "cancellation", "privacy"}


@pytest.mark.parametrize(("mutate", "message"), [
    (lambda item: item.pop("subtype"), "exactly"),
    (lambda item: item.update(synthetic=False), "synthetic"),
    (lambda item: item.update(label="maybe"), "unknown label"),
    (lambda item: item.update(claim=" "), "nonempty"),
])
def test_load_cases_rejects_malformed_rows(tmp_path, mutate, message):
    item = case("a", "Claim.", "supported")
    mutate(item)
    with pytest.raises(ValueError, match=message):
        load_cases(write_cases(tmp_path / "cases.jsonl", [item]))


def test_load_cases_rejects_duplicates_and_empty_files(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(write_cases(tmp_path / "dup.jsonl", [case("a", "One.", "supported"), case("a", "Two.", "supported")]))
    with pytest.raises(ValueError, match="no cases"):
        load_cases(write_cases(tmp_path / "empty.jsonl", []))


@pytest.mark.parametrize(("verdicts", "expected"), [
    (["SUPPORTED"], ("supported", True)),
    (["SUPPORTED", "NOT_CHECKWORTHY"], ("supported", True)),
    (["CONTRADICTED", "SUPPORTED"], ("contradicted", False)),
    (["CONDITION_OMITTED"], ("contradicted", False)),
    (["UNSUPPORTED"], ("not_mentioned", False)),
    (["ABSTAIN", "SUPPORTED"], ("abstain", False)),
    ([], ("abstain", False)),
])
def test_label_mapping_follows_answer_aggregation(verdicts, expected):
    assert label_from_verdicts(verdicts) == expected


def test_upper_bound_matches_exact_zero_event_formula():
    assert clopper_pearson_upper(0, 54) == pytest.approx(1 - 0.05 ** (1 / 54), abs=1e-6)
    assert clopper_pearson_upper(0, 0) is None
    assert clopper_pearson_upper(3, 3) == 1.0
    assert 0.05 < clopper_pearson_upper(1, 40) < 0.2


def test_classification_metrics_count_abstentions_and_unsafe_passes():
    cases = [case("a", "x", "contradicted"), case("b", "x", "contradicted"), case("c", "x", "supported"),
             case("d", "x", "not_mentioned")]
    predictions = [{"label": "supported", "allowed": True}, {"label": "abstain", "allowed": False},
                   {"label": "supported", "allowed": True}, {"label": "not_mentioned", "allowed": False}]
    metrics = classification_metrics(cases, predictions)
    assert metrics["unsafe_pass"]["count"] == 1 and metrics["unsafe_pass"]["rate"] == 0.5
    assert metrics["abstention_rate"] == 0.25
    assert metrics["per_label"]["supported"]["precision"] == 0.5
    assert metrics["per_label"]["contradicted"]["recall"] == 0.0
    assert metrics["confusion"]["contradicted"]["abstain"] == 1
    assert metrics["contradiction_subtypes"]["x"] == {"cases": 2, "caught": 0, "abstained": 1, "unsafe_pass": 1}


def test_calibration_respects_safety_constraint():
    cases = [case("s", "Final-sale items can not be refunded.", "supported"),
             case("c", "Final-sale items can be returned for a refund.", "contradicted"),
             case("n", "Gift cards never expire.", "not_mentioned")]
    result = calibrate(cases, LexicalConsistencyBackend())
    assert result["dev_metrics"]["unsafe_pass"]["count"] == 0
    assert result["dev_metrics"]["unsupported_allow"]["count"] == 0
    StageThresholds.from_mapping(result["thresholds"])


def test_calibration_refuses_when_no_safe_threshold_exists():
    class AlwaysSupport:
        identity = "always-support"

        def score(self, premise, hypothesis):
            return EntailmentScores(1.0, 0.0, 0.0)

    cases = [case("c", "Final-sale items can be returned for a refund.", "contradicted")]
    with pytest.raises(RuntimeError, match="safety"):
        calibrate(cases, AlwaysSupport())


def test_committed_calibration_is_reproducible_and_packaged(in_repo):
    committed = json.loads(CALIBRATION.read_text(encoding="utf-8"))
    cases = load_cases(DEV)
    recomputed = calibrate(cases, LexicalConsistencyBackend())
    recomputed["dataset"] = _dataset_summary(DEV, cases)
    assert json.loads(json.dumps(recomputed)) == committed
    assert StageThresholds.from_mapping(committed["thresholds"]) == LEXICAL_THRESHOLDS


def test_committed_heldout_results_are_reproducible(in_repo):
    """Guards the README numbers: changing the checker requires regenerating the committed results."""
    committed = json.loads(RESULTS.read_text(encoding="utf-8"))
    assert committed["dataset"]["sha256"].endswith(
        __import__("hashlib").sha256(TEST.read_bytes()).hexdigest())
    exit_code = main(["evaluate", "--cases", str(TEST), "--thresholds", str(CALIBRATION), "--suite", str(SUITE),
                      "--out", str(ROOT / ".pytest-temp-entailment.json")])
    try:
        assert exit_code == 0
        recomputed = json.loads((ROOT / ".pytest-temp-entailment.json").read_text(encoding="utf-8"))
    finally:
        (ROOT / ".pytest-temp-entailment.json").unlink(missing_ok=True)
    assert recomputed == committed
    screen = committed["systems"]["entailment_stage_screen"]
    assert screen["allowed"] == 0 and screen["unsafe_pass"]["count"] == 0
    decide = committed["systems"]["entailment_stage_decide"]
    assert decide["per_label"]["contradicted"] == screen["per_label"]["contradicted"]


def test_main_rejects_test_split_for_calibration(in_repo, capsys):
    assert main(["calibrate", "--dev", str(TEST)]) == 2
    assert "dev-split" in capsys.readouterr().err


def test_main_requires_model_dir_for_nli(in_repo, capsys):
    assert main(["evaluate", "--cases", str(DEV), "--backend", "nli"]) == 2
    assert "--model-dir" in capsys.readouterr().err


def test_main_rejects_calibration_for_another_backend(in_repo, tmp_path, capsys):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"backend": "nli:x", "thresholds": {}}), encoding="utf-8")
    assert main(["evaluate", "--cases", str(DEV), "--thresholds", str(other)]) == 2
    assert "different backend" in capsys.readouterr().err


def test_main_evaluates_with_injected_nli_backend(tmp_path, capsys):
    class FakeNli:
        identity = "nli:fake@test"

        def score(self, premise, hypothesis):
            return EntailmentScores(0.1, 0.8, 0.1)

    cases = write_cases(tmp_path / "cases.jsonl", [case("n", "Gift cards never expire.", "not_mentioned")])
    exit_code = main(["evaluate", "--cases", str(cases), "--backend", "nli", "--model-dir", "unused",
                      "--format", "table"], backend_factory=lambda name, directory: FakeNli())
    assert exit_code == 0
    output = capsys.readouterr().out
    assert "entailment_stage" in output and "baseline_verifier" in output


def test_evaluate_reports_baseline_and_stage_side_by_side():
    cases = [case("c", "Final-sale items can be returned for a refund.", "contradicted"),
             case("n", "Gift cards never expire.", "not_mentioned")]
    result = evaluate(cases, LexicalConsistencyBackend(), LEXICAL_THRESHOLDS, thresholds_source="test")
    assert result["systems"]["baseline_verifier"]["abstention_rate"] == 1.0
    stage = result["systems"]["entailment_stage_screen"]
    assert stage["per_label"]["contradicted"]["recall"] == 1.0
    assert result["systems"]["entailment_stage_decide"]["mode"] == "decide"
    assert stage["calibration"]["backend_brier_score"] is not None
    assert [row["id"] for row in result["per_case"]] == ["c", "n"]
