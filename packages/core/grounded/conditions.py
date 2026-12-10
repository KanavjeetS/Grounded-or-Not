"""Extract only clearly delimited conditional and exception phrases."""

import re

_PREFIX = re.compile(
    r"^\s*(?P<clause>(?:if|unless|provided\s+that|only\s+if|as\s+long\s+as|"
    r"when|whenever|except\s+(?:when|if)|subject\s+to)\b[^,;.!?]+)(?=[,;])",
    re.IGNORECASE,
)
_SUFFIX = re.compile(
    r"\b(?P<clause>(?:if|unless|only\s+if|provided\s+that|as\s+long\s+as|"
    r"except\s+(?:when|if))\b[^,;.!?]+)$",
    re.IGNORECASE,
)


def extract_condition_spans(text: str) -> list[list[int]]:
    """Return half-open offsets for delimited condition or exception clauses.

    Ambiguous clauses without a clear comma, semicolon, or sentence-final boundary
    are left unmarked. Markers preserve text; they do not establish logical scope.
    """
    spans: set[tuple[int, int]] = set()
    prefix = _PREFIX.search(text)
    suffix = _SUFFIX.search(text)
    if prefix is not None:
        spans.add(prefix.span("clause"))
    if suffix is not None:
        spans.add(suffix.span("clause"))
    return [list(span) for span in sorted(spans)]
