"""Deterministic surface extraction for explicit duration expressions.

Spans are half-open Unicode code-point offsets into the unmodified input text.
The normalizer records what was written; it does not decide whether the duration
is attached to a particular action or supported by policy.
"""

import re
from typing import Any


_SMALL_NUMBERS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}
_ONES = "one|two|three|four|five|six|seven|eight|nine"
_NUMBER_WORDS = "|".join(_SMALL_NUMBERS)
_TENS_WORDS = "|".join(_TENS)
_NUMBER = rf"(?:[0-9]+|(?:{_TENS_WORDS})(?:[- ](?:{_ONES}))?|(?:{_NUMBER_WORDS}))"
_DURATION = re.compile(
    rf"(?<![\w.\-−–—])(?P<number>{_NUMBER})\s+(?:(?P<basis>business|calendar)\s+)?(?P<unit>days?|weeks?)\b",
    re.IGNORECASE,
)
_RANGE_DURATION = re.compile(
    rf"(?<![\w.\-−–—])(?P<lower>{_NUMBER})\s*(?P<separator>[-−–—]|to|through)\s*"
    rf"(?P<upper>{_NUMBER})\s+(?:(?P<basis>business|calendar)\s+)?(?P<unit>days?|weeks?)\b",
    re.IGNORECASE,
)
_BETWEEN_DURATION = re.compile(
    rf"\bbetween\s+(?P<lower>{_NUMBER})\s+and\s+(?P<upper>{_NUMBER})\s+"
    rf"(?:(?P<basis>business|calendar)\s+)?(?P<unit>days?|weeks?)\b",
    re.IGNORECASE,
)
_COMPARATOR = re.compile(
    r"\b(?P<term>within|up\s+to|at\s+most|at\s+least|more\s+than|less\s+than|over|under|exactly)\s*$",
    re.IGNORECASE,
)
_RANGE_NEGATION = re.compile(r"\b(?:not|never|no|no\s+more\s+than|no\s+less\s+than)\s*$", re.IGNORECASE)
_COMPARATORS = {"within": "<=", "up to": "<=", "at most": "<=", "at least": ">=",
                "more than": ">", "less than": "<", "over": ">", "under": "<", "exactly": "=="}
_ANCHOR = re.compile(r"\s+(?:of|from|after)\s+(?:the\s+)?(?P<anchor>delivery|purchase|request|order)\b", re.IGNORECASE)
_RANGE_PREFIX = re.compile(rf"(?:{_NUMBER})\s*(?:-|−|–|—|to|through|and|or)\s*$", re.IGNORECASE)


def _number(text: str) -> int:
    if text.isascii() and text.isdigit():
        return int(text)
    words = text.lower().replace("-", " ").split()
    if words[0] in _TENS:
        return _TENS[words[0]] + (_SMALL_NUMBERS[words[1]] if len(words) == 2 else 0)
    return _SMALL_NUMBERS[words[0]]


def extract_durations(text: str) -> list[dict[str, Any]]:
    """Extract explicit day and week durations without inferring missing facts."""
    durations = []
    covered_ranges: list[tuple[int, int]] = []
    range_matches = list(_RANGE_DURATION.finditer(text)) + list(_BETWEEN_DURATION.finditer(text))
    for match in sorted(range_matches, key=lambda item: item.start()):
        prefix = text[max(0, match.start() - 80):match.start()]
        if _COMPARATOR.search(prefix) or _RANGE_NEGATION.search(prefix):
            continue
        lower_text, upper_text = match.group("lower"), match.group("upper")
        if any(value.isdigit() and len(value) > 12 for value in (lower_text, upper_text)):
            continue
        lower, upper = _number(lower_text), _number(upper_text)
        if lower > upper:
            continue
        basis = (match.group("basis") or "calendar").lower()
        unit = match.group("unit").lower()
        if unit.startswith("week") and basis == "business":
            continue
        factor = 7 if unit.startswith("week") else 1
        lower, upper = lower * factor, upper * factor
        start = match.start()
        anchor = None
        anchor_span = None
        anchor_match = _ANCHOR.match(text, match.end())
        ambiguous_anchor = r"\s+(?:or\b|and\s+(?:the\s+)?(?:delivery|purchase|request|order)\b)"
        if anchor_match and not re.match(ambiguous_anchor, text[anchor_match.end():], re.IGNORECASE):
            anchor = anchor_match.group("anchor").lower()
            anchor_span = list(anchor_match.span("anchor"))
        durations.append({
            "range": [lower, upper],
            "unit": "business_day" if basis == "business" else "calendar_day",
            "comparator": None,
            "anchor": anchor,
            "span": [start, match.end()],
            "anchor_span": anchor_span,
            "text": text[start:match.end()],
        })
        covered_ranges.append((match.start(), match.end()))

    for match in _DURATION.finditer(text):
        if any(start <= match.start() < end for start, end in covered_ranges):
            continue
        prefix = text[max(0, match.start() - 80):match.start()]
        # Do not turn the final number of a range or a negative number into a
        # standalone deadline. Range and negation binding need separate analysis.
        if _RANGE_PREFIX.search(prefix) or re.search(r"(?:[-−–—]|\bminus)\s*$", prefix, re.IGNORECASE):
            continue
        basis = (match.group("basis") or "calendar").lower()
        unit = match.group("unit").lower()
        if unit.startswith("week") and basis == "business":
            continue
        number_text = match.group("number")
        if number_text.isdigit() and len(number_text) > 12:
            continue
        value = _number(number_text)
        if unit.startswith("week"):
            value *= 7
        comparator_match = _COMPARATOR.search(prefix)
        comparator = None
        start = match.start()
        if comparator_match:
            before = prefix[:comparator_match.start()]
            if re.search(r"\b(?:not|never|no)\s*$", before, re.IGNORECASE):
                continue
            comparator_text = " ".join(comparator_match.group("term").lower().split())
            comparator = _COMPARATORS[comparator_text]
            start = max(0, match.start() - 80) + comparator_match.start()
        anchor = None
        anchor_span = None
        anchor_match = _ANCHOR.match(text, match.end())
        ambiguous_anchor = r"\s+(?:or\b|and\s+(?:the\s+)?(?:delivery|purchase|request|order)\b)"
        if anchor_match and not re.match(ambiguous_anchor, text[anchor_match.end():], re.IGNORECASE):
            anchor = anchor_match.group("anchor").lower()
            anchor_span = list(anchor_match.span("anchor"))
        durations.append({
            "value": value,
            "unit": "business_day" if basis == "business" else "calendar_day",
            "comparator": comparator,
            "anchor": anchor,
            "span": [start, match.end()],
            "anchor_span": anchor_span,
            "text": text[start:match.end()],
        })
    return durations
