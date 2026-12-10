"""Conservative guards applied before provisional claim spans are emitted."""

from typing import Any

from grounded.normalization import extract_durations
from grounded.conditions import extract_condition_spans
from grounded.surface_markers import extract_surface_markers


def guard_segmentation(answer: str, segmentation: dict[str, Any]) -> dict[str, Any]:
    """Keep candidate spans only when source content and critical slots stay covered."""
    spans = segmentation.get("spans")
    if not isinstance(spans, list) or not spans:
        return _fallback(answer, "Segmentation returned no claim spans.")

    previous_end = 0
    normalized_spans: list[tuple[int, int]] = []
    for span in spans:
        if (not isinstance(span, list) or len(span) != 2
                or any(type(offset) is not int for offset in span)):
            return _fallback(answer, "Segmentation returned an invalid source span.")
        start, end = span
        if start < previous_end or start < 0 or end <= start or end > len(answer):
            return _fallback(answer, "Segmentation returned overlapping or out-of-range source spans.")
        if answer[previous_end:start].strip():
            return _fallback(answer, "Segmentation left answer text outside claim spans.")
        normalized_spans.append((start, end))
        previous_end = end
    if answer[previous_end:].strip():
        return _fallback(answer, "Segmentation left trailing answer text outside claim spans.")

    critical_spans = [
        tuple(duration["span"]) for duration in extract_durations(answer)
    ] + [
        tuple(marker["span"]) for marker in extract_surface_markers(answer)
    ]
    critical_spans.extend(tuple(span) for span in extract_condition_spans(answer))
    if any(not any(start <= slot_start and slot_end <= end for start, end in normalized_spans)
           for slot_start, slot_end in critical_spans):
        return _fallback(answer, "Critical source slot falls outside a claim span.")
    return segmentation


def _fallback(answer: str, reason: str) -> dict[str, Any]:
    return {"method": "full_answer_fallback", "reason": reason, "spans": [[0, len(answer)]]}
