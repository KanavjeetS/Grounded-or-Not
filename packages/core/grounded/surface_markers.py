"""Extract literal modality, negation and quantifier markers with source spans.

These markers record surface forms only. They do not assign scope, bind a marker
to a proposition, or determine a claim's polarity or verdict.
"""

import re
from typing import Any


_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_ONES = r"(?:one|two|three|four|five|six|seven|eight|nine)"
_NUMBER_WORD = (
    rf"(?:zero|{_ONES}|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|"
    rf"twenty(?:[- ]{_ONES})?|thirty(?:[- ]{_ONES})?|forty(?:[- ]{_ONES})?|fifty(?:[- ]{_ONES})?|"
    rf"sixty(?:[- ]{_ONES})?|seventy(?:[- ]{_ONES})?|eighty(?:[- ]{_ONES})?|ninety(?:[- ]{_ONES})?)"
)
_NUMERIC = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_AMOUNT_NUMBER = rf"(?:{_NUMERIC}|{_NUMBER_WORD})"
_MONEY = re.compile(
    rf"(?<![\w.])(?:-?(?:US\$|C\$|A\$|[$€£₹¥])\s*{_AMOUNT_NUMBER}|"
    rf"(?:USD|CAD|AUD|EUR|GBP|INR|JPY)\s*-?\s*{_AMOUNT_NUMBER}|"
    rf"{_AMOUNT_NUMBER}\s*(?:USD|CAD|AUD|EUR|GBP|INR|JPY|dollars?|euros?|pounds?))(?![\w.])",
    re.IGNORECASE,
)
_DATE = re.compile(
    rf"(?<![\w.])(?:\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/-]\d{{1,2}}[/-]\d{{2,4}}|"
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}(?:\s+\d{{4}})?)(?![\w.])",
    re.IGNORECASE,
)
_PATTERNS = {
    "modality": re.compile(r"\b(?:must|may|will|can|could|might|should|shall|would)\b", re.IGNORECASE),
    "negation": re.compile(
        r"\b(?:cannot|can't|won't|wouldn't|shouldn't|mustn't|isn't|aren't|wasn't|weren't|"
        r"hasn't|haven't|hadn't|don't|doesn't|didn't|never|neither|nor|not|no)\b",
        re.IGNORECASE,
    ),
    "quantifier": re.compile(
        r"\b(?:no\s+more\s+than|no\s+less\s+than|at\s+least|at\s+most|each|every|all|any|some|none|only|exactly)\b",
        re.IGNORECASE,
    ),
    "money": _MONEY,
    "date": _DATE,
    "quantity": re.compile(rf"(?<![\w.])[-−]?(?:{_NUMERIC}|{_NUMBER_WORD})(?![\w.])", re.IGNORECASE),
}


def extract_surface_markers(text: str) -> list[dict[str, Any]]:
    """Return exact marker text and half-open Unicode code-point offsets."""
    markers: list[dict[str, Any]] = [
        {"kind": kind, "text": match.group(), "span": list(match.span())}
        for kind, pattern in _PATTERNS.items()
        for match in pattern.finditer(text)
    ]
    non_quantity_spans: list[list[int]] = [
        marker["span"] for marker in markers if marker["kind"] in {"money", "date"}
    ]
    markers = [
        marker for marker in markers
        if marker["kind"] != "quantity" or not any(
            start <= marker["span"][0] and marker["span"][1] <= end
            for start, end in non_quantity_spans
        )
    ]
    markers.sort(key=lambda marker: (marker["span"][0], marker["span"][1], marker["kind"]))
    return markers
