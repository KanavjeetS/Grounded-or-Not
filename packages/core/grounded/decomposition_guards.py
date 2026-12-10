"""Conservative guards applied before provisional claim spans are emitted."""

import re
from typing import Any

from grounded.normalization import extract_durations
from grounded.conditions import extract_condition_spans
from grounded.surface_markers import extract_surface_markers
from grounded.money import extract_money
from grounded.dates import extract_dates
from grounded.quantities import extract_quantities

_CONTEXT_REFERENCE = re.compile(
    r"\b(?P<personal>i|me|my|mine|we|us|our|ours|you|your|yours|he|him|his|she|her|hers|"
    r"it|its|they|them|their|theirs)\b|"
    r"\b(?P<demonstrative>this|that|these|those)\b|"
    r"\b(?P<spatial>here|there)\b|"
    r"\b(?P<temporal>now|today|yesterday|tomorrow|tonight)\b",
    re.IGNORECASE,
)


def extract_context_references(text: str) -> list[dict[str, Any]]:
    """Locate surface references without claiming to resolve their referents."""
    references: list[dict[str, Any]] = []
    for match in _CONTEXT_REFERENCE.finditer(text):
        kind = next(name for name in ("personal", "demonstrative", "spatial", "temporal")
                    if match.group(name) is not None)
        if (kind == "spatial" and match.group().casefold() == "there"
                and re.match(r"\s+(?:is|are|was|were|has|have|had)\b", text[match.end():], re.IGNORECASE)):
            continue
        references.append({
            "kind": f"{kind}_reference",
            "text": match.group(),
            "span": list(match.span()),
        })
    return references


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
    critical_spans.extend(tuple(amount["span"]) for amount in extract_money(answer))
    critical_spans.extend(tuple(calendar_date["span"]) for calendar_date in extract_dates(answer))
    critical_spans.extend(tuple(quantity["span"]) for quantity in extract_quantities(answer))
    critical_spans.extend(
        tuple(reference["span"]) for reference in extract_context_references(answer)
    )
    if any(not any(start <= slot_start and slot_end <= end for start, end in normalized_spans)
           for slot_start, slot_end in critical_spans):
        return _fallback(answer, "Critical source slot falls outside a claim span.")
    return segmentation


def _fallback(answer: str, reason: str) -> dict[str, Any]:
    return {"method": "full_answer_fallback", "reason": reason, "spans": [[0, len(answer)]]}
