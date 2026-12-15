"""Suggest conservative same-document links for policy text references."""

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
_DEFINITION = re.compile(
    r"[\"“‘](?P<term>[^\"”’'‘“\r\n]{2,80})[\"”’]\s+"
    r"(?:means|shall\s+mean|refers?\s+to|includes|is\s+defined\s+as|has\s+the\s+meaning)\b",
    re.IGNORECASE,
)
_UNQUOTED_DEFINITION = re.compile(
    r"(?:^|(?<=[.;:]\s))(?:(?:[Aa]n?|[Tt]he)\s+)?"
    r"(?P<term>[A-Z][A-Za-z0-9’'-]*(?:[ \t]+[A-Za-z][A-Za-z0-9’'-]*){0,4})[ \t]+"
    r"(?i:means|shall\s+mean|refers?\s+to|includes|is\s+defined\s+as|has\s+the\s+meaning)\b"
)


def _term_key(term: str) -> str:
    return " ".join(term.casefold().split())


def _term_pattern(term: str) -> re.Pattern[str]:
    phrase = r"\s+".join(re.escape(part) for part in term.split())
    return re.compile(rf"(?<!\w){phrase}(?!\w)", re.IGNORECASE)


def propose_crossrefs(
    snapshot: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Suggest unreviewed edges and unresolved references from paragraph text.

    Explicit section or clause references, explicitly quoted defined terms,
    and narrowly formatted sentence-leading unquoted definitions are recognized.
    Resolution never crosses documents; all inferred edges remain review-only.
    """
    headings: defaultdict[tuple[str, str], list[str]] = defaultdict(list)
    definitions: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    definition_spans: defaultdict[tuple[str, str], dict[str, list[list[int]]]] = defaultdict(dict)
    definition_terms: dict[tuple[str, str], str] = {}
    heading_spans: dict[str, tuple[int, int]] = {}
    for clause in snapshot["clauses"]:
        match = _HEADING.match(clause["text"])
        if match:
            number = next(value for value in match.groups() if value is not None)
            headings[(clause["document_id"], number)].append(clause["clause_id"])
            heading_spans[clause["clause_id"]] = match.span()
        definitions_in_clause = [*_DEFINITION.finditer(clause["text"]),
                                 *_UNQUOTED_DEFINITION.finditer(clause["text"])]
        for definition in definitions_in_clause:
            term = " ".join(definition.group("term").split())
            key = (clause["document_id"], _term_key(term))
            definitions[key].add(clause["clause_id"])
            definition_spans[key].setdefault(clause["clause_id"], []).append(
                [clause["chars"][0] + definition.start("term"),
                 clause["chars"][0] + definition.end("term")]
            )
            definition_terms.setdefault(key, term)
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
    definitions_by_document: defaultdict[
        str, list[tuple[str, list[tuple[str, list[list[int]]]], re.Pattern[str]]]
    ] = defaultdict(list)
    for key, definition_clause_ids in sorted(definitions.items()):
        document_id, _normalized_term = key
        definition_targets = [
            (clause_id, sorted(definition_spans[key][clause_id]))
            for clause_id in sorted(definition_clause_ids)
        ]
        definitions_by_document[document_id].append(
            (definition_terms[key], definition_targets, _term_pattern(definition_terms[key]))
        )
    for clause in snapshot["clauses"]:
        source = clause["clause_id"]
        for term, target_entries, term_pattern in definitions_by_document[clause["document_id"]]:
            target_ids = [target[0] for target in target_entries]
            if source in target_ids:
                continue
            for match in term_pattern.finditer(clause["text"]):
                span = [clause["chars"][0] + match.start(), clause["chars"][0] + match.end()]
                if len(target_entries) == 1:
                    target_id, target_spans = target_entries[0]
                    edges[source].append({"target": target_id, "kind": "definition",
                                          "term": term, "chars": span,
                                          "definition_chars": target_spans[0]})
                else:
                    issues[source].append({"kind": "definition", "term": term, "chars": span,
                                           "status": "ambiguous", "candidates": target_ids,
                                           "candidate_definition_chars": [
                                               {"clause": target_id, "chars": target_spans[0]}
                                               for target_id, target_spans in target_entries
                                           ]})
    for source in edges:
        edges[source].sort(key=lambda edge: (edge["chars"], edge["target"], edge.get("kind", "section")))
    for source in issues:
        issues[source].sort(key=lambda issue: (issue["chars"], issue.get("section", issue.get("term", ""))))
    return edges, issues
