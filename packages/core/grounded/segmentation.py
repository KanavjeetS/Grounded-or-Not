"""Conservative sentence candidates with exact answer offsets.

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
_LIMIT = 32


def segment_answer(answer: str) -> dict[str, Any]:
    """Return provisional sentence spans or the complete answer on uncertainty."""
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
