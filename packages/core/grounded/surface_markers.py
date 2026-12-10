"""Extract literal modality, negation and quantifier markers with source spans.

These markers record surface forms only. They do not assign scope, bind a marker
to a proposition, or determine a claim's polarity or verdict.
"""

import re
from typing import Any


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
}


def extract_surface_markers(text: str) -> list[dict[str, Any]]:
    """Return exact marker text and half-open Unicode code-point offsets."""
    markers = [
        {"kind": kind, "text": match.group(), "span": list(match.span())}
        for kind, pattern in _PATTERNS.items()
        for match in pattern.finditer(text)
    ]
    markers.sort(key=lambda marker: (marker["span"][0], marker["span"][1], marker["kind"]))
    return markers
