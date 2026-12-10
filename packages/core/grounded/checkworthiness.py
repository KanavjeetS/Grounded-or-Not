"""Small, conservative surface checks for conversational pleasantries."""

import re

_NON_CLAIM_PHRASE = re.compile(
    r"(?:hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you|"
    r"you['’]re welcome|you are welcome|no problem|my pleasure|i['’]m sorry|i am sorry|"
    r"i apologize|we apologize|sorry about that|thank you for your patience|"
    r"thanks for your patience|i appreciate your patience|happy to help|glad to help|"
    r"happy to assist|glad to assist|please let me know if you have any questions|"
    r"let me know if you need anything else)[.!?]*",
    re.IGNORECASE,
)


def is_standalone_nonclaim_phrase(text: str) -> bool:
    """Return true only for a complete, explicitly listed conversational phrase."""
    return _NON_CLAIM_PHRASE.fullmatch(text.strip()) is not None
