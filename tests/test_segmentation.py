import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from grounded.segmentation import segment_answer
from grounded.verifier import verify


def test_provisional_sentences_preserve_unicode_and_duration_offsets():
    answer = "📦 Refunds are allowed.\r\nRequests take within two weeks of delivery."
    report = verify(answer, "Policy")
    assert report["segmentation"]["method"] == "provisional_sentence_boundaries"
    assert [claim["text"] for claim in report["claims"]] == ["📦 Refunds are allowed.", "Requests take within two weeks of delivery."]
    assert [claim["claim_id"] for claim in report["claims"]] == ["c1", "c2"]
    assert all(claim["verdict"] == "ABSTAIN" and answer[slice(*claim["answer_span"])] == claim["text"] for claim in report["claims"])
    duration, = report["claims"][1]["slots"]["durations"]
    assert answer[slice(*duration["span"])] == "within two weeks"
    assert answer[slice(*duration["anchor_span"])] == "delivery"
    assert report["answer_verdict"] == "NEEDS_REVIEW"
    assert "candidate_retrieval" not in report["claims"][1]
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)


@pytest.mark.parametrize("answer", [
    "Refunds are permitted. Unless the item is clearance.",
    "Refunds are permitted. This applies only to unused items.",
    "Refunds are permitted. If the item is unused, submit a request.",
    "Returns are available. You can ask for help. However, clearance items are excluded.",
    "Refunds are allowed. 🧾 Unless final-sale.",
])
def test_dependencies_remain_whole_when_detected(answer):
    result = segment_answer(answer)
    assert result["method"] == "full_answer_fallback"
    assert result["spans"] == [[0, len(answer)]]
    assert verify(answer, "Policy")["claims"][0]["text"] == answer


def test_abbreviations_and_limit_do_not_create_spurious_candidates():
    answer = "Contact Dr. Smith. Refunds take 14 days."
    result = segment_answer(answer)
    assert [answer[slice(*span)] for span in result["spans"]] == ["Contact Dr. Smith.", "Refunds take 14 days."]
    long_answer = " ".join(f"Sentence {index}." for index in range(40))
    result = segment_answer(long_answer)
    assert result["method"] == "full_answer_fallback"
    assert result["spans"] == [[0, len(long_answer)]]


def test_lowercase_and_unicode_sentence_starts_keep_exact_candidate_spans():
    answer = "refunds are available. contact support. política aplicável."

    result = segment_answer(answer)

    assert result["method"] == "provisional_sentence_boundaries"
    assert [answer[slice(*span)] for span in result["spans"]] == [
        "refunds are available.", "contact support.", "política aplicável.",
    ]


def test_lowercase_dependent_sentence_still_falls_back_to_full_answer():
    answer = "refunds are available. unless the item is clearance."

    result = segment_answer(answer)

    assert result["method"] == "full_answer_fallback"
    assert result["spans"] == [[0, len(answer)]]
