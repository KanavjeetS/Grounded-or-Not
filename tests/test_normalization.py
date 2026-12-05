import pytest
import json
from pathlib import Path
from jsonschema import Draft202012Validator

from grounded.normalization import extract_durations
from grounded.verifier import verify


@pytest.mark.parametrize("text,value,unit,comparator,anchor", [
    ("Within two weeks of delivery", 14, "calendar_day", "<=", "delivery"),
    ("at least 14 business days from purchase", 14, "business_day", ">=", "purchase"),
    ("more than twenty-one calendar days after the request", 21, "calendar_day", ">", "request"),
    ("exactly 1 day", 1, "calendar_day", "==", None),
    ("14 days", 14, "calendar_day", None, None),
])
def test_duration_normalization_preserves_surface_and_anchor(text, value, unit, comparator, anchor):
    duration, = extract_durations(text)
    assert (duration["value"], duration["unit"], duration["comparator"], duration["anchor"]) == (value, unit, comparator, anchor)
    assert text[slice(*duration["span"])] == duration["text"]
    if anchor:
        assert text[slice(*duration["anchor_span"])].lower() == anchor


def test_multiple_durations_keep_unicode_codepoint_offsets():
    text = "📦 Return within two weeks of delivery and processing takes 7 business days."
    durations = extract_durations(text)
    assert [item["value"] for item in durations] == [14, 7]
    assert [item["unit"] for item in durations] == ["calendar_day", "business_day"]
    assert durations[0]["anchor"] == "delivery"
    for item in durations:
        assert text[slice(*item["span"])] == item["text"]
    report = verify(text, "Example policy")
    assert report["claims"][0]["slots"]["durations"] == durations
    assert report["answer_verdict"] == "NEEDS_REVIEW"
    assert report["claims"][0]["materiality"] is None
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)


@pytest.mark.parametrize("text", [
    "Refunds take 5–7 business days.", "Refunds take 5 - 7 days.",
    "Refunds take between five and seven days.", "Refunds take 5 or 7 days.",
    "Refunds take 1.5 days.", "Refunds take minus 3 days.",
    "Not within 14 days.", "Refunds take two business weeks.",
    "Refunds take 9999999999999999999999 days.",
])
def test_ambiguous_or_unsupported_duration_is_not_invented(text):
    assert extract_durations(text) == []


def test_multiple_possible_anchors_are_left_unresolved():
    duration, = extract_durations("within 14 days of delivery or purchase")
    assert duration["anchor"] is None
    assert duration["anchor_span"] is None
