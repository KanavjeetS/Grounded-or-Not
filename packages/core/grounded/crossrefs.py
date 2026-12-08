"""Suggest same-document links for explicit numbered section references."""

from collections import defaultdict
import re
from typing import Any


_HEADING = re.compile(r"^\s*(?:(?:section|clause)\s+|§\s*)(\d+(?:\.\d+)*)\b|^\s*(\d+\.\d+(?:\.\d+)*)(?=[.)\s:]|$)|^\s*(\d+)\.(?=\s)", re.IGNORECASE)
_REFERENCE = re.compile(r"\b(?:section|clause)\s+(\d+(?:\.\d+)*)\b|§\s*(\d+(?:\.\d+)*)\b", re.IGNORECASE)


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
            number = match.group(1) or match.group(2)
            targets = sorted(headings[(clause["document_id"], number)])
            span = [clause["chars"][0] + match.start(), clause["chars"][0] + match.end()]
            if len(targets) == 1:
                edges[source].append({"target": targets[0], "section": number, "chars": span})
            else:
                issues[source].append({"section": number, "chars": span,
                                       "status": "missing" if not targets else "ambiguous", "candidates": targets})
    return edges, issues
