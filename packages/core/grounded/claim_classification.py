"""Conservative surface classification for sentence candidates."""

import re

from grounded.checkworthiness import is_standalone_nonclaim_phrase

_INSTRUCTION = re.compile(
    r"^(?:please\s+)?(?:click|select|submit|choose|contact|visit|open|send|upload|"
    r"provide|enter|check|review|confirm|call|keep|hold|wait|follow|read|sign|"
    r"attach|reply|return|cancel|update|remove|delete|save|download|install|"
    r"restart|reset|try|make|use|do|don't|never|always)\b",
    re.IGNORECASE,
)
_HEDGE = re.compile(
    r"\b(?:maybe|perhaps|possibly|probably|likely|unlikely|apparently|"
    r"i\s+(?:think|believe|guess|suspect|expect)|it\s+seems|may|might|could)\b",
    re.IGNORECASE,
)


def classify_sentence(text: str) -> tuple[str, str]:
    """Return a provisional content kind and the surface rule that selected it.

    These labels describe form only. They never establish factuality, scope, or
    whether a candidate can safely receive an automatic verdict.
    """
    candidate = text.strip()
    if is_standalone_nonclaim_phrase(candidate):
        return "pleasantry", "exact_surface_allowlist"
    if candidate.endswith("?"):
        return "question_back", "terminal_question_mark"
    if _INSTRUCTION.match(candidate):
        return "instruction", "leading_imperative_allowlist"
    if _HEDGE.search(candidate):
        return "hedge", "surface_hedge_marker"
    if candidate:
        return "factual_candidate", "conservative_default"
    return "unclassified", "empty_candidate"
