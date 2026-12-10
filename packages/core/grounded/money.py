"""Normalize explicit money expressions without guessing ambiguous currencies."""

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from grounded.surface_markers import extract_surface_markers

_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
         "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_NUMBER_WORD = re.compile(
    r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"thirty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|forty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"fifty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|sixty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"seventy(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|eighty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"ninety(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?)\b",
    re.IGNORECASE,
)
_NUMERIC = re.compile(r"(?<![\w.])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\w.])")
_CURRENCY_TOKENS = re.compile(
    r"US\$|C\$|A\$|USD|CAD|AUD|EUR|GBP|INR|JPY|[$€£₹¥]|dollars?|euros?|pounds?",
    re.IGNORECASE,
)
_CURRENCY_CODES = {
    "us$": "USD", "usd": "USD", "c$": "CAD", "cad": "CAD", "a$": "AUD", "aud": "AUD",
    "€": "EUR", "eur": "EUR", "euros": "EUR", "euro": "EUR",
    "£": "GBP", "gbp": "GBP", "pounds": "GBP", "pound": "GBP",
    "₹": "INR", "inr": "INR", "¥": None, "jpy": "JPY", "japanese yen": "JPY",
}


def _word_value(value: str) -> int:
    words = value.lower().replace("-", " ").split()
    if words[0] in _TENS:
        return _TENS[words[0]] + (_WORDS[words[1]] if len(words) == 2 else 0)
    return _WORDS[words[0]]


def extract_money(text: str) -> list[dict[str, Any]]:
    """Return literal amounts with exact spans and only unambiguous currency codes."""
    amounts: list[dict[str, Any]] = []
    for marker in extract_surface_markers(text):
        if marker["kind"] != "money":
            continue
        expression = marker["text"]
        number_match = _NUMERIC.search(expression)
        word_match = None if number_match else _NUMBER_WORD.search(expression)
        match = number_match or word_match
        if match is None:
            continue
        literal = match.group().replace(",", "")
        if word_match is not None:
            value = Decimal(_word_value(literal))
        else:
            try:
                value = Decimal(literal)
            except InvalidOperation:
                continue
        currency = None
        tokens = [token.group().casefold() for token in _CURRENCY_TOKENS.finditer(expression)]
        if len(tokens) == 1:
            currency = _CURRENCY_CODES.get(tokens[0])
        amounts.append({
            "value": format(value, "f"),
            "currency": currency,
            "text": expression,
            "span": marker["span"],
        })
    return amounts
