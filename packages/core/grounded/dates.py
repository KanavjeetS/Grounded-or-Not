"""Normalize explicit, unambiguous calendar dates without resolving relative time."""

from datetime import date
import re
from typing import Any

from grounded.surface_markers import extract_surface_markers

_ISO = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})$")
_MONTH_FIRST = re.compile(
    r"^(?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2})(?P<suffix>st|nd|rd|th)?[,]?\s+(?P<year>\d{4})$",
    re.IGNORECASE,
)
_DAY_FIRST = re.compile(
    r"^(?P<day>\d{1,2})(?P<suffix>st|nd|rd|th)?\s+(?P<month>[A-Za-z]+)\s+(?P<year>\d{4})$",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7,
    "july": 7, "aug": 8, "august": 8, "sep": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _month_number(value: str) -> int | None:
    return _MONTHS.get(value.casefold())


def _normalize_date(value: str) -> str | None:
    iso_match = _ISO.fullmatch(value)
    if iso_match:
        year, iso_month, iso_day = (int(iso_match.group(name)) for name in ("year", "month", "day"))
        try:
            return date(year, iso_month, iso_day).isoformat()
        except ValueError:
            return None

    match = _MONTH_FIRST.fullmatch(value) or _DAY_FIRST.fullmatch(value)
    if match is None:
        # Numeric day/month dates need locale or customer context to disambiguate.
        return None
    month_number = _month_number(match.group("month"))
    if month_number is None:
        return None
    day_number = int(match.group("day"))
    suffix = match.group("suffix")
    if suffix is not None:
        expected_suffix = "th" if 10 < day_number % 100 < 14 else {
            1: "st", 2: "nd", 3: "rd",
        }.get(day_number % 10, "th")
        if suffix.casefold() != expected_suffix:
            return None
    try:
        return date(int(match.group("year")), month_number, day_number).isoformat()
    except ValueError:
        return None


def extract_dates(text: str) -> list[dict[str, Any]]:
    """Return valid full-year calendar dates in a locale-independent ISO form."""
    results: list[dict[str, Any]] = []
    for marker in extract_surface_markers(text):
        if marker["kind"] != "date":
            continue
        value = _normalize_date(marker["text"])
        if value is not None:
            results.append({"value": value, "text": marker["text"], "span": marker["span"]})
    return results
