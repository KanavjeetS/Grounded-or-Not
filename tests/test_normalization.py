import pytest
import json
from pathlib import Path
from jsonschema import Draft202012Validator

from grounded.contracts import validate_report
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


@pytest.mark.parametrize("text,expected,unit,anchor", [
    ("Refunds take 5–7 business days of delivery.", [5, 7], "business_day", "delivery"),
    ("Refunds take 5 - 7 days from purchase.", [5, 7], "calendar_day", "purchase"),
    ("Refunds take five to seven days after the request.", [5, 7], "calendar_day", "request"),
    ("Refunds take between five and seven days.", [5, 7], "calendar_day", None),
    ("Refunds take 1 to 2 weeks.", [7, 14], "calendar_day", None),
])
def test_duration_ranges_preserve_full_surface_and_offsets(text, expected, unit, anchor):
    duration, = extract_durations(text)
    assert duration["range"] == expected
    assert "value" not in duration
    assert duration["unit"] == unit
    assert duration["comparator"] is None
    assert duration["anchor"] == anchor
    assert text[slice(*duration["span"])] == duration["text"]
    if anchor:
        assert text[slice(*duration["anchor_span"])].lower() == anchor
    report = verify(text, "Example policy")
    assert report["claims"][0]["slots"]["durations"] == [duration]
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(report)
    report["claims"][0]["slots"]["durations"][0]["range"] = [expected[1], expected[0]]
    with pytest.raises(ValueError, match="ordered"):
        validate_report(report)


@pytest.mark.parametrize("text", [
    "Refunds take 5 or 7 days.", "Refunds take 7–5 business days.",
    "Refunds take 1.5 days.", "Refunds take minus 3 days.",
    "Not within 14 days.", "Refunds take two business weeks.",
    "Not between five and seven days.", "No more than 5–7 days.",
    "Not 5–7 days.", "Within 5–7 days.",
    "Refunds take 9999999999999999999999 days.",
])
def test_ambiguous_or_unsupported_duration_is_not_invented(text):
    assert extract_durations(text) == []


def test_multiple_possible_anchors_are_left_unresolved():
    duration, = extract_durations("within 14 days of delivery or purchase")
    assert duration["anchor"] is None
    assert duration["anchor_span"] is None
