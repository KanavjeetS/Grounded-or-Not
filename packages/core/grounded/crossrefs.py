"""Suggest same-document links for explicit numbered section references."""

from collections import defaultdict
import re
from typing import Any


_HEADING = re.compile(r"^\s*(?:(?:section|clause)\s+|§\s*)(\d+(?:\.\d+)*)\b|^\s*(\d+\.\d+(?:\.\d+)*)(?=[.)\s:]|$)|^\s*(\d+)\.(?=\s)", re.IGNORECASE)
_SECTION_NUMBER = r"\d+(?:\.\d+)*"
_SECTION_LIST = rf"{_SECTION_NUMBER}(?:\s*(?:(?:,\s*(?:and\s+|or\s+)?)|(?:and|or)\s+){_SECTION_NUMBER})*"
_REFERENCE = re.compile(
    rf"\b(?:sections?|clauses?)\s+(?P<words>{_SECTION_LIST})|§{{1,2}}\s*(?P<symbols>{_SECTION_LIST})",
    re.IGNORECASE,
)
_REFERENCE_NUMBER = re.compile(_SECTION_NUMBER)


def propose_crossrefs(
    snapshot: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Suggest unreviewed edges and unresolved references from paragraph text.

    Only explicit singular section or clause references and section numbers at
    paragraph starts are recognized. Resolution never crosses documents.
    """
    headings: defaultdict[tuple[str, str], list[str]] = defaultdict(list)
    heading_spans: dict[str, tuple[int, int]] = {}
    for clause in snapshot["clauses"]:
        match = _HEADING.match(clause["text"])
        if match:
            number = next(value for value in match.groups() if value is not None)
            headings[(clause["document_id"], number)].append(clause["clause_id"])
            heading_spans[clause["clause_id"]] = match.span()
    edges: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    issues: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for clause in snapshot["clauses"]:
        source = clause["clause_id"]
        for match in _REFERENCE.finditer(clause["text"]):
            if source in heading_spans and match.start() < heading_spans[source][1]:
                continue
            numbers = match.group("words") or match.group("symbols")
            number_matches = list(_REFERENCE_NUMBER.finditer(numbers))
            group = "words" if match.group("words") is not None else "symbols"
            marker = match.group(0)[:match.start(group) - match.start()].strip().casefold()
            for number_match in number_matches:
                number = number_match.group()
                if len(number_matches) == 1 and marker in {"section", "clause", "§"}:
                    number_start, number_end = match.span()
                else:
                    number_start = match.start(group) + number_match.start()
                    number_end = match.start(group) + number_match.end()
                targets = sorted(headings[(clause["document_id"], number)])
                span = [clause["chars"][0] + number_start, clause["chars"][0] + number_end]
                if len(targets) == 1:
                    edges[source].append({"target": targets[0], "section": number, "chars": span})
                else:
                    issues[source].append({"section": number, "chars": span,
                                           "status": "missing" if not targets else "ambiguous", "candidates": targets})
    return edges, issues
