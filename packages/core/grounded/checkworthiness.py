"""Small, conservative surface checks for conversational pleasantries."""

import re

_PLEASANTRY = re.compile(
    r"(?:hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you|"
    r"you['’]re welcome|you are welcome|no problem|my pleasure)[.!?]*",
    re.IGNORECASE,
)


def is_standalone_pleasantry(text: str) -> bool:
    """Return true only for a complete, explicitly listed pleasantry."""
    return _PLEASANTRY.fullmatch(text.strip()) is not None
