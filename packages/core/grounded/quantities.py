"""Normalize explicit scalar quantities and adjacent comparators."""

from decimal import Decimal, InvalidOperation
import re
from typing import Any

from grounded.normalization import extract_durations
from grounded.surface_markers import extract_surface_markers

_SMALL = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
         "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_NUMBER = re.compile(r"^-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_WORD_TOKEN = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
    r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"thirty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|forty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"fifty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|sixty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"seventy(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|eighty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"ninety(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?)"
)
_NUMBER_TOKEN = rf"(?:-?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?|{_WORD_TOKEN})"
_RANGE = re.compile(
    rf"\bbetween\s+{_NUMBER_TOKEN}\s+and\s+{_NUMBER_TOKEN}\b|"
    rf"(?<![\w.]){_NUMBER_TOKEN}\s*(?:-|–|—|to|through)\s*{_NUMBER_TOKEN}(?![\w.])",
    re.IGNORECASE,
)
_COMPARATOR = re.compile(
    r"\b(?P<term>not\s+less\s+than|not\s+more\s+than|no\s+less\s+than|no\s+more\s+than|"
    r"at\s+least|at\s+most|up\s+to|within|more\s+than|less\s+than|over|under|exactly)\s*$",
    re.IGNORECASE,
)
_COMPARATORS = {
    "not less than": ">=", "no less than": ">=", "at least": ">=", "more than": ">", "over": ">",
    "not more than": "<=", "no more than": "<=", "at most": "<=", "up to": "<=", "within": "<=",
    "less than": "<", "under": "<", "exactly": "==",
}
_UNIT = re.compile(
    r"^\s*(?P<unit>%|items?|products?|orders?|attempts?|customers?|accounts?|payments?|"
    r"people|persons?|users?|claims?|tickets?)(?=\s|[,;.!?]|$)",
    re.IGNORECASE,
)
_UNIT_NORMALIZATION = {
    "item": "item", "items": "item", "product": "product", "products": "product",
    "order": "order", "orders": "order", "attempt": "attempt", "attempts": "attempt",
    "customer": "customer", "customers": "customer", "account": "account", "accounts": "account",
    "payment": "payment", "payments": "payment", "person": "person", "persons": "person",
    "people": "person", "user": "user", "users": "user", "claim": "claim", "claims": "claim",
    "ticket": "ticket", "tickets": "ticket", "%": "percent",
}


def _word_value(value: str) -> int:
    words = value.casefold().replace("-", " ").split()
    if words[0] in _TENS:
        return _TENS[words[0]] + (_SMALL[words[1]] if len(words) == 2 else 0)
    return _SMALL[words[0]]


def extract_quantities(text: str) -> list[dict[str, Any]]:
    """Return scalar values with local spans, excluding date, money, duration and range values."""
    durations = [tuple(item["span"]) for item in extract_durations(text)]
    ranges = [match.span() for match in _RANGE.finditer(text)]
    results: list[dict[str, Any]] = []
    for marker in extract_surface_markers(text):
        if marker["kind"] != "quantity":
            continue
        number_start, number_end = marker["span"]
        if any(start <= number_start and number_end <= end for start, end in durations):
            continue
        if any(start <= number_start and number_end <= end for start, end in ranges):
            continue
        prefix = text[max(0, number_start - 80):number_start]
        suffix = text[number_end:]
        raw_value = marker["text"]
        try:
            value = format(Decimal(raw_value.replace(",", "")), "f") if _NUMBER.fullmatch(raw_value) else str(_word_value(raw_value))
        except (InvalidOperation, KeyError, IndexError):
            continue
        comparator_match = _COMPARATOR.search(prefix)
        comparator = None
        start = number_start
        if comparator_match is not None:
            term = " ".join(comparator_match.group("term").casefold().split())
            comparator = _COMPARATORS[term]
            start = max(0, number_start - 80) + comparator_match.start()
        unit_match = _UNIT.match(suffix)
        unit = _UNIT_NORMALIZATION[unit_match.group("unit").casefold()] if unit_match is not None else None
        end = number_end + unit_match.end() if unit_match is not None else number_end
        results.append({
            "value": value,
            "comparator": comparator,
            "unit": unit,
            "text": text[start:end],
            "span": [start, end],
        })
    return results
