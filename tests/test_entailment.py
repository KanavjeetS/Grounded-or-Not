import json
import math
import random

import pytest

from grounded.contracts import validate_report
from grounded.entailment import (
    LEXICAL_THRESHOLDS,
    EntailmentScores,
    EntailmentStage,
    LexicalConsistencyBackend,
    NliEntailmentBackend,
    StageThresholds,
    apply_entailment_stage,
    verify_with_entailment,
)
from grounded.replay import report_hash
from grounded.verifier import EXHAUSTIVE_CLAUSE_LIMIT, verify

POLICY = "Unused items in their original packaging can be returned for a full refund within 30 days of delivery."
LEXICAL = LexicalConsistencyBackend()


def scores(entailment: float, neutral: float, contradiction: float, *signals: str) -> EntailmentScores:
    return EntailmentScores(entailment, neutral, contradiction, signals)


class FixedBackend:
    """Return scripted scores per paragraph so the stage logic is tested in isolation."""

    def __init__(self, by_paragraph: dict[str, EntailmentScores] | EntailmentScores):
        self.by_paragraph = by_paragraph
        self.calls: list[tuple[str, str]] = []

    @property
    def identity(self) -> str:
        return "fixed-test-backend"

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        self.calls.append((premise, hypothesis))
        if isinstance(self.by_paragraph, EntailmentScores):
            return self.by_paragraph
        return self.by_paragraph[premise]


class RaisingBackend:
    identity = "raising-test-backend"

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        raise RuntimeError("model unavailable")


def stage(backend: object, thresholds: StageThresholds = LEXICAL_THRESHOLDS, *,
          emit_support: bool = True) -> EntailmentStage:
    return EntailmentStage(backend, thresholds, emit_support=emit_support)  # type: ignore[arg-type]


# --- lexical backend --------------------------------------------------------------------------


@pytest.mark.parametrize(("claim", "signal"), [
    ("You can return unused items within 60 days of delivery for a full refund.", "number_mismatch:duration"),
    ("You can return any item within 30 days of delivery for a full refund.", "universal_overreach"),
    ("Unused items in their original packaging cannot be returned for a full refund.", "negation_flip"),
    ("Unused items in their original packaging can be returned for a full refund within 30 days of purchase.",
     "anchor_mismatch:purchase!=delivery"),
])
def test_lexical_backend_flags_contradiction_signals(claim, signal):
    result = LEXICAL.score(POLICY, claim)
    assert signal in result.signals
    assert result.contradiction > result.entailment


def test_lexical_backend_supports_paraphrase_with_number_words():
    result = LEXICAL.score(POLICY, "Unused items in original packaging may be returned within thirty days "
                                   "after delivery for a full refund.")
    assert result.entailment >= LEXICAL_THRESHOLDS.support
    assert result.contradiction == 0.0


def test_lexical_backend_distinguishes_business_and_calendar_days():
    policy = "Refunds are issued within 5 to 7 business days after we receive the return."
    assert "unit_mismatch" in LEXICAL.score(policy, "Refunds are issued within 5 to 7 calendar days.").signals
    assert LEXICAL.score(policy, "Refunds are issued within 5-7 business days.").contradiction == 0.0


def test_lexical_backend_compares_years_and_days_approximately():
    policy = "We retain chat transcripts for 90 days, after which they are permanently deleted."
    assert "number_mismatch:duration" in LEXICAL.score(policy, "Chat transcripts are retained for 1 year.").signals
    warranty = "All appliances include a 1-year limited warranty covering defects in materials and workmanship."
    assert LEXICAL.score(warranty, "Appliances come with a twelve-month limited warranty.").contradiction == 0.0


def test_lexical_backend_aligns_numbers_with_the_right_clause():
    policy = "Standard delivery takes 3 to 5 business days. Express delivery takes 1 to 2 business days."
    assert LEXICAL.score(policy, "Express delivery takes 1-2 business days.").entailment == 1.0
    swapped = LEXICAL.score(policy, "Standard delivery takes 1 to 2 business days.")
    assert "number_mismatch:duration" in swapped.signals


def test_lexical_backend_uses_comparators_to_pick_the_clause():
    policy = ("Annual plans cancelled within 14 days of purchase receive a full refund; after 14 days, "
              "no refund is given.")
    assert LEXICAL.score(policy, "Annual plans cancelled after 14 days are not refunded.").contradiction == 0.0
    assert "negation_flip" in LEXICAL.score(policy, "Annual plans cancelled after 14 days get a refund.").signals


def test_lexical_backend_flags_dropped_threshold_conditions():
    policy = "Standard shipping is free on orders over $50. Orders under $50 pay a flat $5.99 shipping fee."
    assert "condition_dropped" in LEXICAL.score(policy, "Standard shipping is free.").signals
    assert LEXICAL.score(policy, "Standard shipping is free for orders over $50.").entailment == 1.0


def test_lexical_backend_blocks_support_when_subject_restriction_is_dropped():
    result = LEXICAL.score(POLICY, "You can get a full refund within 30 days of delivery.")
    assert "subject_restriction_dropped" in result.signals
    assert result.entailment < LEXICAL_THRESHOLDS.support


def test_lexical_backend_contrast_terms_cannot_be_supported():
    policy = "We notify affected customers by email within 72 hours of confirming a data breach."
    result = LEXICAL.score(policy, "Affected customers are notified by phone within 72 hours.")
    assert any(signal.startswith("contrast:") for signal in result.signals)
    assert result.entailment <= 0.2


def test_lexical_backend_treats_unrelated_claims_as_neutral():
    result = LEXICAL.score(POLICY, "Gift cards never expire.")
    assert result.neutral > result.entailment
    assert result.contradiction == 0.0


def test_lexical_backend_handles_empty_content_and_is_deterministic():
    assert LEXICAL.score(POLICY, "Yes.").neutral == 1.0
    first = LEXICAL.score(POLICY, "Final-sale items can be returned.")
    assert first == LEXICAL.score(POLICY, "Final-sale items can be returned.")


# --- score and threshold contracts ------------------------------------------------------------


@pytest.mark.parametrize("values", [(0.5, 0.5, 0.5), (math.nan, 0.5, 0.5), (1.2, -0.2, 0.0)])
def test_scores_reject_invalid_distributions(values):
    with pytest.raises(ValueError):
        EntailmentScores(*values)


def test_thresholds_validate_and_digest_stably():
    with pytest.raises(ValueError, match="veto"):
        StageThresholds(support=0.8, contradiction=0.4, unsupported=0.6, veto=0.5)
    with pytest.raises(ValueError):
        StageThresholds(support=0.0, contradiction=0.4, unsupported=0.6, veto=0.2)
    with pytest.raises(ValueError, match="exactly"):
        StageThresholds.from_mapping({"support": 0.8})
    same = StageThresholds.from_mapping({"support": 0.8, "contradiction": 0.45, "unsupported": 0.6, "veto": 0.2})
    assert same == LEXICAL_THRESHOLDS
    assert same.digest() == LEXICAL_THRESHOLDS.digest()


# --- stage decisions --------------------------------------------------------------------------


def test_stage_fails_closed_on_backend_errors():
    decision = stage(RaisingBackend()).decide("Any claim.", ["Any paragraph."])
    assert decision.verdict == "ABSTAIN"
    assert decision.reason == "backend_error:RuntimeError"


def test_stage_fails_closed_on_wrong_score_type():
    class WrongType:
        identity = "wrong"

        def score(self, premise, hypothesis):
            return {"entailment": 1.0, "neutral": 0.0, "contradiction": 0.0}

    assert stage(WrongType()).decide("Claim.", ["Paragraph."]).verdict == "ABSTAIN"


def test_stage_veto_blocks_support_when_another_paragraph_conflicts():
    backend = FixedBackend({"A": scores(0.99, 0.01, 0.0), "B": scores(0.5, 0.25, 0.25)})
    decision = stage(backend).decide("Claim.", ["A", "B"])
    assert decision.verdict == "ABSTAIN"
    backend = FixedBackend({"A": scores(0.99, 0.01, 0.0), "B": scores(0.0, 1.0, 0.0)})
    decision = stage(backend).decide("Claim.", ["A", "B"])
    assert decision.verdict == "SUPPORTED"
    assert decision.paragraph_index == 0


def test_stage_requires_every_paragraph_neutral_for_unsupported():
    backend = FixedBackend({"A": scores(0.0, 1.0, 0.0), "B": scores(0.5, 0.5, 0.0)})
    assert stage(backend).decide("Claim.", ["A", "B"]).verdict == "ABSTAIN"
    backend = FixedBackend({"A": scores(0.0, 1.0, 0.0), "B": scores(0.1, 0.9, 0.0)})
    decision = stage(backend).decide("Claim.", ["A", "B"])
    assert decision.verdict == "UNSUPPORTED"
    assert decision.confidence == 0.9


def test_stage_contradiction_takes_precedence_over_support():
    backend = FixedBackend({"A": scores(0.95, 0.05, 0.0), "B": scores(0.1, 0.1, 0.8)})
    decision = stage(backend).decide("Claim.", ["A", "B"])
    assert decision.verdict == "CONTRADICTED"
    assert decision.paragraph_index == 1


def test_stage_never_allows_below_thresholds_for_random_scores():
    rng = random.Random(20261221)
    thresholds = LEXICAL_THRESHOLDS
    for _ in range(2000):
        paragraphs = [f"p{index}" for index in range(rng.randint(1, 4))]
        table = {}
        for paragraph in paragraphs:
            raw = [rng.random() for _ in range(3)]
            total = sum(raw)
            entailment, contradiction = raw[0] / total, raw[2] / total
            table[paragraph] = EntailmentScores(entailment, max(0.0, 1.0 - entailment - contradiction), contradiction)
        decision = stage(FixedBackend(table)).decide("Claim.", paragraphs)
        if decision.verdict == "SUPPORTED":
            assert max(item.entailment for item in table.values()) >= thresholds.support
            assert max(item.contradiction for item in table.values()) < thresholds.veto
        assert stage(FixedBackend(table)).decide("Claim.", paragraphs, allow_support=False).verdict != "SUPPORTED"


def test_default_screen_mode_never_emits_support():
    backend = FixedBackend(scores(1.0, 0.0, 0.0))
    screen = EntailmentStage(backend, LEXICAL_THRESHOLDS)
    assert screen.mode == "screen" and "/screen/" in screen.identity
    assert screen.decide("Claim.", ["A"]).verdict == "ABSTAIN"
    assert stage(backend).decide("Claim.", ["A"]).verdict == "SUPPORTED"
    contradiction = FixedBackend(scores(0.0, 0.1, 0.9))
    assert EntailmentStage(contradiction, LEXICAL_THRESHOLDS).decide("Claim.", ["A"]).verdict == "CONTRADICTED"
    claim = "You can return unused items in original packaging within thirty days of delivery for a full refund."
    assert verify_with_entailment(claim, POLICY)["answer_verdict"] == "NEEDS_REVIEW"


def test_stage_rejects_empty_inputs():
    assert stage(LEXICAL).decide(" ", [POLICY]).verdict == "ABSTAIN"
    assert stage(LEXICAL).decide("Claim.", []).verdict == "ABSTAIN"


# --- report integration -----------------------------------------------------------------------


def test_report_integration_decides_and_keeps_contract():
    report = verify_with_entailment("You can return unused items within 60 days of delivery for a full refund.",
                                    POLICY)
    validate_report(report)
    claim = report["claims"][0]
    assert claim["verdict"] == "CONTRADICTED"
    assert claim["decided_by"] == "entailment_stage_v1/lexical-consistency-v1"
    assert claim["evidence"][0]["text"] == POLICY
    assert "number_mismatch:duration" in claim["rule_trace"]["rules"]
    assert report["answer_verdict"] == "POLICY_VIOLATION"
    assert report["provenance"]["degraded"] is True
    assert report["provenance"]["models"]["entailment_stage"].startswith("entailment_stage_v1/screen/lexical")
    assert report["provenance"]["report_hash"] == report_hash(report)
    assert report["report_id"] != verify("You can return unused items within 60 days of delivery for a full "
                                         "refund.", POLICY)["report_id"]


def test_report_integration_supports_and_marks_unsupported():
    supported = verify_with_entailment("You can return unused items in original packaging within thirty days "
                                       "of delivery for a full refund.", POLICY, stage=stage(LEXICAL))
    assert supported["answer_verdict"] == "GROUNDED"
    assert 0 < supported["claims"][0]["confidence"] <= 1
    unsupported = verify_with_entailment("Gift cards are sold in three designs.", POLICY)
    assert unsupported["claims"][0]["verdict"] == "UNSUPPORTED"
    assert unsupported["claims"][0]["evidence"] == []
    assert "no_evidence_reason" in unsupported["claims"][0]
    assert unsupported["answer_verdict"] == "PARTIALLY_GROUNDED"


def test_report_integration_does_not_change_rule_decisions():
    echo = "Final-sale items cannot be returned or refunded."
    baseline = verify(echo, echo)
    assert baseline["claims"][0]["decided_by"] == "exact_policy_echo_v1"
    backend = FixedBackend(scores(0.0, 0.0, 1.0))
    result = apply_entailment_stage(baseline, stage(backend))
    assert result["claims"][0]["verdict"] == "SUPPORTED"
    assert result["claims"][0]["decided_by"] == "exact_policy_echo_v1"
    assert backend.calls == []


def test_report_integration_abstains_on_backend_error_and_records_reason():
    result = apply_entailment_stage(verify("Refunds take 3 days.", POLICY), stage(RaisingBackend()))
    assert result["claims"][0]["verdict"] == "ABSTAIN"
    assert result["claims"][0]["rule_trace"]["reason"] == "backend_error:RuntimeError"
    assert result["answer_verdict"] == "NEEDS_REVIEW"


def test_report_integration_blocks_support_for_unresolved_references():
    backend = FixedBackend(scores(1.0, 0.0, 0.0))
    result = apply_entailment_stage(verify("It can be returned within 30 days.", POLICY), stage(backend))
    claim = result["claims"][0]
    assert claim["verdict"] == "ABSTAIN"
    assert claim["rule_trace"]["blockers"] == ["unresolved_context_reference"]
    contradicted = apply_entailment_stage(verify("It can be returned within 30 days.", POLICY),
                                          stage(FixedBackend(scores(0.0, 0.0, 1.0))))
    assert contradicted["claims"][0]["verdict"] == "CONTRADICTED"


def test_report_integration_allows_participant_pronouns():
    backend = FixedBackend(scores(1.0, 0.0, 0.0))
    result = apply_entailment_stage(verify("You can return it soon.", POLICY), stage(backend))
    assert result["claims"][0]["verdict"] == "ABSTAIN"  # "it" is unresolved
    result = apply_entailment_stage(verify("You can return unused items.", POLICY), stage(backend))
    assert result["claims"][0]["verdict"] == "SUPPORTED"


def test_report_integration_skips_non_factual_claims():
    backend = FixedBackend(scores(1.0, 0.0, 0.0))
    result = apply_entailment_stage(verify("Can I return unused items?", POLICY), stage(backend))
    assert result["claims"][0]["verdict"] == "ABSTAIN"
    assert backend.calls == []


def test_report_integration_requires_complete_retrieval():
    policy = "\n\n".join(f"Clause {index} says item {index} ships free." for index in range(EXHAUSTIVE_CLAUSE_LIMIT + 1))
    backend = FixedBackend(scores(1.0, 0.0, 0.0))
    result = apply_entailment_stage(verify("Item 3 ships free.", policy), stage(backend))
    assert result["claims"][0]["verdict"] == "ABSTAIN"
    assert backend.calls == []


def test_report_integration_scores_every_policy_paragraph():
    policy = POLICY + "\n\nFinal-sale items cannot be returned or refunded."
    backend = FixedBackend({POLICY: scores(1.0, 0.0, 0.0),
                            "Final-sale items cannot be returned or refunded.": scores(0.0, 0.7, 0.3)})
    result = apply_entailment_stage(verify("Final-sale items are returnable.", policy), stage(backend))
    assert result["claims"][0]["verdict"] == "ABSTAIN"
    assert len(backend.calls) == 2


def test_report_integration_does_not_mutate_input():
    report = verify("You can return unused items within 60 days of delivery for a full refund.", POLICY)
    before = json.dumps(report, sort_keys=True)
    apply_entailment_stage(report, stage(LEXICAL))
    assert json.dumps(report, sort_keys=True) == before


# --- optional NLI backend ---------------------------------------------------------------------


class FakeNliScorer:
    def __init__(self, values):
        self.values = values

    def score(self, evidence, claim):
        return self.values


def test_nli_backend_adapts_fake_scorer_and_drives_the_stage():
    backend = NliEntailmentBackend(FakeNliScorer({"entailment": 0.97, "neutral": 0.02, "contradiction": 0.01}),
                                   "nli:fake@test")
    result = backend.score("premise", "claim")
    assert result.entailment == pytest.approx(0.97)
    report = verify_with_entailment("Refunds are fast.", POLICY,
                                    stage=EntailmentStage(backend, StageThresholds(0.95, 0.95, 0.95, 0.5),
                                                          emit_support=True))
    assert report["claims"][0]["verdict"] == "SUPPORTED"
    assert report["claims"][0]["decided_by"] == "entailment_stage_v1/nli:fake@test"


@pytest.mark.parametrize("values", [
    {"entailment": 0.9, "neutral": 0.9, "contradiction": 0.0},
    {"entailment": math.nan, "neutral": 0.5, "contradiction": 0.5},
    {"entailment": 1.0, "neutral": 0.0},
    {"entailment": True, "neutral": 0.0, "contradiction": 0.0},
    ["not", "a", "mapping"],
])
def test_nli_backend_invalid_outputs_fail_closed(values):
    backend = NliEntailmentBackend(FakeNliScorer(values), "nli:fake@test")
    with pytest.raises(ValueError):
        backend.score("premise", "claim")
    report = verify_with_entailment("Refunds are fast.", POLICY,
                                    stage=EntailmentStage(backend, StageThresholds(0.5, 0.5, 0.5, 0.2),
                                                          emit_support=True))
    assert report["claims"][0]["verdict"] == "ABSTAIN"
    assert report["answer_verdict"] == "NEEDS_REVIEW"


def test_nli_backend_requires_scorer_and_identity():
    with pytest.raises(TypeError):
        NliEntailmentBackend(object(), "nli:x")
    with pytest.raises(ValueError):
        NliEntailmentBackend(FakeNliScorer({}), " ")


def test_nli_backend_from_missing_model_directory_fails(tmp_path):
    with pytest.raises((ValueError, RuntimeError, OSError)):
        NliEntailmentBackend.from_model_directory(str(tmp_path / "missing"))


# --- module entry point -----------------------------------------------------------------------


def test_module_entry_point_prints_summary_and_json(tmp_path, capsys):
    from grounded.entailment import main

    policy = tmp_path / "policy.txt"
    answer = tmp_path / "answer.txt"
    policy.write_text("Final-sale and clearance items are not refundable.\n", encoding="utf-8")
    answer.write_text("Final-sale items can be refunded.\n", encoding="utf-8")
    assert main(["--policy", str(policy), "--answer", str(answer)]) == 0
    output = capsys.readouterr().out
    assert output.startswith("Verdict: POLICY_VIOLATION (stage screen mode)")
    assert "signals: negation_flip" in output
    assert main(["--policy", str(policy), "--answer", str(answer), "--json", "--decide"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "/decide/" in report["provenance"]["models"]["entailment_stage"]
    assert main(["--policy", str(tmp_path / "missing.txt"), "--answer", str(answer)]) == 2
