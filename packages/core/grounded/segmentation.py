"""Conservative sentence and explicit-list candidates with exact answer offsets.

These spans are provisional and never authorize a verdict. A trained segmenter,
decontextualizer and decomposition guards are still required for production.
"""

import re
from typing import Any


_BOUNDARY = re.compile(r"[.!?](?=\s+[^\W\d_])")
_ABBREVIATION = re.compile(r"(?:\b(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|no)|\b[A-Z])\.$", re.IGNORECASE)
_DEPENDENT_START = re.compile(
    r"^(?:unless|if|provided|except|however|but|although|though|while|when|only|otherwise|"
    r"this|that|these|those|it|its|they|their|them|he|she|his|her|which|who|where|"
    r"and|or|also|therefore|instead|subject|provided|as\s+long\s+as)\b", re.IGNORECASE)
_CROSS_SENTENCE_REFERENCE = re.compile(
    r"\b(?:i|me|my|mine|we|us|our|ours|you|your|yours|this|that|these|those|"
    r"it|its|they|their|them|he|she|his|her|which|who)\b",
    re.IGNORECASE,
)
_BULLET_LINE = re.compile(r"^[ \t]*[-*•][ \t]+(?P<item>\S.*?)[ \t]*$")
_LIMIT = 32


def segment_answer(answer: str) -> dict[str, Any]:
    """Return provisional sentence/list spans or the complete answer on uncertainty."""
    list_spans = _explicit_list_spans(answer)
    if list_spans is not None:
        return {"method": "provisional_list_boundaries",
                "reason": "Explicit list items are separate review candidates; their meaning is not verified.",
                "spans": list_spans}

    spans = []
    start = 0
    for match in _BOUNDARY.finditer(answer):
        end = match.end()
        if match.group() == "." and _ABBREVIATION.search(answer[max(start, end - 30):end]):
            continue
        next_start = end
        while next_start < len(answer) and answer[next_start].isspace():
            next_start += 1
        if next_start >= len(answer) or _DEPENDENT_START.match(answer[next_start:]):
            return {"method": "full_answer_fallback", "reason": "Possible cross-sentence dependency.", "spans": [[0, len(answer)]]}
        spans.append([start, end])
        start = next_start
        if len(spans) >= _LIMIT:
            return {"method": "full_answer_fallback", "reason": "Sentence candidate limit exceeded.", "spans": [[0, len(answer)]]}
    spans.append([start, len(answer)])
    if len(spans) == 1:
        return {"method": "full_answer_fallback", "reason": "No independent sentence boundary was selected.", "spans": [[0, len(answer)]]}
    if any(_CROSS_SENTENCE_REFERENCE.search(answer[candidate_start:candidate_end])
           for candidate_start, candidate_end in spans):
        return {"method": "full_answer_fallback",
                "reason": "A sentence contains a reference that may depend on customer or answer context.",
                "spans": [[0, len(answer)]]}
    return {"method": "provisional_sentence_boundaries", "reason": "Sentence candidates have not been semantically verified.", "spans": spans}


def _explicit_list_spans(answer: str) -> list[list[int]] | None:
    """Split only a complete, consistently marked list; otherwise leave it intact."""
    lines = answer.splitlines(keepends=True)
    if len(lines) < 2:
        return None
    items: list[tuple[int, int, str]] = []
    offset = 0
    for line in lines:
        content = line.rstrip("\r\n")
        if not content.strip():
            offset += len(line)
            continue
        match = _BULLET_LINE.fullmatch(content)
        if match is None:
            return None
        item = match.group("item")
        if _DEPENDENT_START.match(item) or _CROSS_SENTENCE_REFERENCE.search(item):
            return None
        items.append((offset, offset + len(content), item))
        offset += len(line)
    if len(items) < 2 or len(items) > _LIMIT:
        return None
    return [[start, end] for start, end, _ in items]
