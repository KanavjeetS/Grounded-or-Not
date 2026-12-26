"""Fail-closed claim entailment stage behind pluggable backends.

The stage runs after :func:`grounded.verifier.verify` and only revisits claims
that the deterministic verifier left as ``ABSTAIN``. A backend scores one
(policy paragraph, claim) pair as entailment / neutral / contradiction; the
stage turns those scores into a claim verdict with calibrated thresholds.

Safety contract (enforced here and covered by tests):

* Claims already decided by a deterministic rule are never changed.
* Any backend error, invalid score, incomplete clause retrieval, unresolved
  context reference, or non-factual claim keeps the claim at ``ABSTAIN``.
* ``SUPPORTED`` additionally requires that no paragraph shows even a weak
  contradiction signal (the veto threshold), so a conflicting clause elsewhere
  in the policy blocks an allow.
* ``UNSUPPORTED`` and ``CONTRADICTED`` are never ``GROUNDED`` under the answer
  aggregation table, so an uncertain stage cannot widen what is delivered.
* The default *screen* mode never emits ``SUPPORTED`` at all; *decide* mode
  (``emit_support=True``) is opt-in because the held-out run measured unsafe
  passes for it (see ``docs/evaluation/entailment-stage.md``).
* Reports stay marked ``degraded``; the stage is a provisional verifier, not a
  proof of policy compliance.

The default backend, :class:`LexicalConsistencyBackend`, is deterministic and
runs on CPU without model weights. It compares numbers and durations, units,
date anchors, negation, universal quantifiers, and conditions, and measures
how much of the claim's content the policy text covers. It is a strong
baseline for exact-value errors and a weak one for paraphrase and world
knowledge. :class:`NliEntailmentBackend` wraps the pinned ModernBERT NLI
scorer (or any scorer with the same ``score(evidence, claim)`` interface).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import re
import unicodedata
from typing import Any, Literal, Mapping, Protocol

from grounded.aggregation import aggregate_answer
from grounded.contracts import validate_report
from grounded.replay import report_hash

STAGE_VERSION = "entailment_stage_v1"
StageVerdict = Literal["SUPPORTED", "CONTRADICTED", "UNSUPPORTED", "ABSTAIN"]
LABELS = ("entailment", "neutral", "contradiction")

# Pronouns that name the two conversation participants (customer and company)
# rather than an entity introduced earlier in the answer. Every other detected
# context reference ("it", "they", "this", "there", "today") blocks SUPPORTED.
PARTICIPANT_REFERENCES = frozenset({"you", "your", "yours", "we", "our", "ours", "us"})


@dataclass(frozen=True)
class EntailmentScores:
    """Normalized three-way scores for one (premise, hypothesis) pair."""

    entailment: float
    neutral: float
    contradiction: float
    signals: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        values = (self.entailment, self.neutral, self.contradiction)
        if any(not isinstance(value, float) or not math.isfinite(value) or not 0.0 <= value <= 1.0
               for value in values):
            raise ValueError("Entailment scores must be finite floats in [0, 1].")
        if abs(sum(values) - 1.0) > 1e-6:
            raise ValueError("Entailment scores must sum to 1.")

    def as_dict(self) -> dict[str, float]:
        return {"entailment": round(self.entailment, 6), "neutral": round(self.neutral, 6),
                "contradiction": round(self.contradiction, 6)}


class UnsupportedLexicalText(ValueError):
    """Text cannot be represented by the English lexical tokenizer."""


class EntailmentBackend(Protocol):
    """Score whether a policy premise entails, ignores, or contradicts a claim."""

    @property
    def identity(self) -> str:
        """Stable identifier recorded in report provenance."""
        ...

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        ...


@dataclass(frozen=True)
class StageThresholds:
    """Decision thresholds; fit on the dev split only.

    ``veto`` is the contradiction score at which any paragraph blocks a
    ``SUPPORTED`` decision even when it is below ``contradiction``.
    """

    support: float
    contradiction: float
    unsupported: float
    veto: float

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0.0 < value <= 1.0:
                raise ValueError(f"Threshold {name} must be in (0, 1].")
        if self.veto > self.contradiction:
            raise ValueError("The veto threshold cannot exceed the contradiction threshold.")

    def digest(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return "sha256:" + sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "StageThresholds":
        if not isinstance(value, Mapping) or set(value) != {"support", "contradiction", "unsupported", "veto"}:
            raise ValueError("Thresholds need exactly support, contradiction, unsupported and veto.")
        return cls(**{key: float(value[key]) for key in ("support", "contradiction", "unsupported", "veto")})


# Fit by `python -m grounded.entailment_eval calibrate` on eval/entailment/dev.jsonl;
# see eval/entailment/calibration-lexical.json for the search and its dev metrics.
LEXICAL_THRESHOLDS = StageThresholds(support=0.8, contradiction=0.45, unsupported=0.6, veto=0.2)
# Not calibrated in this repository (the model was not run here). These are
# deliberately strict placeholders; calibrate on dev before relying on them.
UNCALIBRATED_NLI_THRESHOLDS = StageThresholds(support=0.98, contradiction=0.98, unsupported=0.98, veto=0.5)


@dataclass(frozen=True)
class StageDecision:
    verdict: StageVerdict
    confidence: float | None
    paragraph_index: int | None
    signals: tuple[str, ...]
    scores: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    reason: str = ""


class EntailmentStage:
    """Map per-paragraph backend scores to one conservative claim verdict.

    By default the stage runs in *screen* mode: it can only add ``CONTRADICTED``
    or ``UNSUPPORTED`` verdicts, so it never widens what is delivered. Pass
    ``emit_support=True`` (*decide* mode) to also emit ``SUPPORTED``; the
    held-out evaluation in ``eval/results`` measured a nonzero unsafe-pass rate
    for that mode, so enable it only behind your own review gate.
    """

    def __init__(self, backend: EntailmentBackend, thresholds: StageThresholds, *,
                 emit_support: bool = False) -> None:
        self.backend = backend
        self.thresholds = thresholds
        self.emit_support = emit_support

    @property
    def mode(self) -> str:
        return "decide" if self.emit_support else "screen"

    @property
    def identity(self) -> str:
        return f"{STAGE_VERSION}/{self.mode}/{self.backend.identity}/thresholds={self.thresholds.digest()}"

    def decide(self, claim: str, paragraphs: list[str], *, allow_support: bool = True,
               allow_unsupported: bool = True) -> StageDecision:
        allow_support = allow_support and self.emit_support
        if not claim.strip() or not paragraphs or any(not paragraph.strip() for paragraph in paragraphs):
            return StageDecision("ABSTAIN", None, None, (), reason="empty_input")
        results: list[EntailmentScores] = []
        try:
            for paragraph in paragraphs:
                scored = self.backend.score(paragraph, claim)
                if not isinstance(scored, EntailmentScores):
                    raise TypeError("Backend returned an unexpected score type.")
                results.append(scored)
        except UnsupportedLexicalText:
            return StageDecision("ABSTAIN", None, None, (), reason="unsupported_lexical_text")
        except Exception as error:  # noqa: BLE001 - every backend failure must fail closed
            return StageDecision("ABSTAIN", None, None, (), reason=f"backend_error:{type(error).__name__}")
        score_dicts = tuple({**item.as_dict(), "signals": list(item.signals)} for item in results)
        signals = tuple(sorted({signal for item in results for signal in item.signals}))
        t = self.thresholds
        contra_index = max(range(len(results)), key=lambda i: results[i].contradiction)
        top_contra = results[contra_index].contradiction
        if top_contra >= t.contradiction and top_contra > results[contra_index].entailment:
            return StageDecision("CONTRADICTED", top_contra, contra_index, results[contra_index].signals,
                                 score_dicts, "contradiction_threshold")
        support_index = max(range(len(results)), key=lambda i: results[i].entailment)
        top_support = results[support_index].entailment
        if (allow_support and top_support >= t.support and top_contra < t.veto
                and top_support > results[support_index].neutral):
            return StageDecision("SUPPORTED", top_support, support_index, results[support_index].signals,
                                 score_dicts, "support_threshold")
        if (allow_unsupported and all(item.neutral >= t.unsupported for item in results)
                and top_contra < t.veto):
            confidence = min(item.neutral for item in results)
            return StageDecision("UNSUPPORTED", confidence, None, signals, score_dicts, "all_paragraphs_neutral")
        return StageDecision("ABSTAIN", None, None, signals, score_dicts, "below_thresholds")


# ---------------------------------------------------------------------------
# Deterministic lexical / numeric consistency backend
# ---------------------------------------------------------------------------

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_COUNT_WORDS = {"once": 1, "twice": 2, "thrice": 3}
# unit token -> (family, multiplier to the family's base unit, approximate conversion)
_UNIT_WORDS: dict[str, tuple[str, int, bool]] = {
    "day": ("duration", 1, False), "days": ("duration", 1, False),
    "week": ("duration", 7, False), "weeks": ("duration", 7, False),
    "month": ("duration", 30, True), "months": ("duration", 30, True),
    "year": ("duration", 365, True), "years": ("duration", 365, True),
    "hour": ("hours", 1, False), "hours": ("hours", 1, False),
    "minute": ("minutes", 1, False), "minutes": ("minutes", 1, False),
    "percent": ("percent", 1, False), "%": ("percent", 1, False),
    "pm": ("clock", 1, False), "am": ("clock", 1, False),
    "time": ("count", 1, False), "times": ("count", 1, False),
}
_LESS = frozenset({"within", "under", "less", "before", "up", "below", "until", "fewer", "maximum"})
_MORE = frozenset({"after", "over", "more", "above", "least", "beyond", "exceeding", "minimum"})
_ANCHOR_LEADS = frozenset({"of", "from", "after", "following", "since"})
_ANCHORS = {
    "delivery": "delivery", "delivered": "delivery", "arrival": "delivery",
    "purchase": "purchase", "purchased": "purchase", "buying": "purchase",
    "order": "order", "ordering": "order", "request": "request", "requesting": "request",
    "receipt": "receipt", "receiving": "receipt",
    "discovering": "discovery", "discovery": "discovery", "finding": "discovery",
    "shipment": "shipment", "shipping": "shipment", "confirming": "confirmation",
    "confirmation": "confirmation", "signup": "signup", "registration": "signup",
}
_NEGATIONS = frozenset({"not", "no", "never", "non", "without", "none", "nothing", "neither", "nor",
                        "unless", "except", "missing"})
_UNIVERSALS = frozenset({"any", "all", "every", "always", "anytime", "everyone", "anyone", "everything",
                         "anything", "regardless"})
_CONDITION_CUES = frozenset({"if", "unless", "except", "provided", "only", "when", "whenever", "before",
                             "over", "under", "above", "below", "least"})
# Opposed terms: a claim using one while the aligned clause uses the other conflicts.
_ANTONYMS = (("free", "fee"), ("require", "optional"), ("include", "exclude"), ("permit", "prohibit"),
             ("accept", "reject"), ("automatic", "manual"))
# Mutually exclusive values of one attribute. A claim naming a different member
# than the policy cannot be supported, but this alone is not a contradiction.
_CONTRAST_SETS = (frozenset({"month", "year", "week"}), frozenset({"email", "text", "phone", "call", "mail"}),
                  frozenset({"standard", "express", "overnight"}), frozenset({"cash", "credit", "check"}))
_STOPWORDS = frozenset("""
a an the of to for in on at by from with and or but as is are was were be been being am do does did
can could may might will would shall should it its this that these those there their they them
you your yours we our ours us customer customers he she his her i me my which who whom whose what
than then so such also just about into onto per via within up out back after once eligible available
allowed able get gets got go goes went take takes taken give gives given make makes made let lets
have has had come comes came carry carries include includes included contain contains
same each other own any all every always anytime everyone anyone everything anything regardless
not no never non without none nothing neither nor unless except if provided only when whenever
before over under above below least less more where while usually generally typically
""".split())
_SYNONYMS = {
    "cancellation": "cancel", "cancelled": "cancel", "canceled": "cancel", "cancelling": "cancel",
    "canceling": "cancel", "cancels": "cancel",
    "refundable": "refund", "refunded": "refund", "refunds": "refund", "reimburse": "refund",
    "retain": "keep", "retained": "keep", "kept": "keep", "store": "keep", "stored": "keep",
    "save": "keep", "saved": "keep", "keeps": "keep",
    "erase": "delete", "erased": "delete", "remove": "delete", "removed": "delete",
    "need": "require", "needs": "require", "needed": "require", "required": "require",
    "requires": "require", "requirement": "require", "must": "require",
    "file": "submit", "filed": "submit", "submitted": "submit", "submits": "submit",
    "find": "discover", "finding": "discover", "found": "discover", "discovering": "discover",
    "discovered": "discover",
    "ask": "request", "asked": "request", "requests": "request", "requested": "request",
    "deliver": "ship", "delivered": "ship", "delivering": "ship", "shipped": "ship", "ships": "ship",
    "shipping": "ship", "delivery": "ship", "deliveries": "ship",
    "sent": "send", "sends": "send", "sending": "send",
    "complimentary": "free",
    "charge": "fee", "charges": "fee", "cost": "fee", "costs": "fee", "fees": "fee",
    "buy": "purchase", "bought": "purchase", "purchased": "purchase",
    "issue": "provide", "issued": "provide", "provided": "provide", "supply": "provide",
    "fix": "repair", "fixed": "repair", "repaired": "repair", "repairs": "repair",
    "replacement": "replace", "replaced": "replace",
    "warranty": "cover", "warranties": "cover", "covered": "cover", "covering": "cover",
    "coverage": "cover", "covers": "cover",
    "annual": "year", "annually": "year", "yearly": "year", "monthly": "month",
    "accidental": "accident", "accidents": "accident",
    "begin": "start", "initiate": "start", "started": "start", "begins": "start", "starts": "start",
    "excluded": "exclude", "excludes": "exclude", "prohibited": "prohibit", "permitted": "permit",
    "automatically": "automatic",
}
_TOKEN = re.compile(r"\$|%|,|\d+(?:\.\d+)?|[a-z]+")
_CLAUSE_SPLIT = re.compile(r"(?<=[.;!?])\s+|;\s*|,\s+(?=(?:and|but)\s)")


@dataclass(frozen=True)
class _Quantity:
    family: str
    low: Decimal
    high: Decimal
    business: bool
    approximate: bool
    comparator: str | None
    anchor: str | None


def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).lower().replace("\u2019", "'").replace("\u2013", "-")
    value = value.replace("\u2014", "-")
    value = re.sub(r"\bcan't\b|\bcannot\b", "can not", value)
    value = re.sub(r"\bwon't\b", "will not", value)
    value = re.sub(r"n't\b", " not", value)
    value = re.sub(r"'(?:ll|re|ve|d)\b", "", value)
    value = re.sub(r"'s\b|s'(?=\s)", "", value)
    value = re.sub(r"\b([ap])\.\s?m\.?", r"\1m", value)
    value = re.sub(r"\bp\.\s?o\.", "po", value)
    value = re.sub(r"\b(?:e\.g|i\.e|etc)\.", "", value)
    value = re.sub(r"(\d)\s*-\s*(\d)", r"\1 to \2", value)
    return value.replace("-", " ")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text)


def _stem(word: str) -> str:
    word = _SYNONYMS.get(word, word)
    for suffix, minimum in (("ies", 5), ("ing", 6), ("ed", 5), ("es", 5), ("ly", 6), ("al", 8), ("s", 4)):
        if word.endswith(suffix) and len(word) >= minimum and not word.endswith("ss"):
            word = word[: -len(suffix)] + ("y" if suffix == "ies" else "")
            break
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]
    return _SYNONYMS.get(word, word)


_STEMMED_ANTONYMS = tuple((_stem(left), _stem(right)) for left, right in _ANTONYMS)
_STEMMED_CONTRASTS = tuple(frozenset(_stem(word) for word in group) for group in _CONTRAST_SETS)
_POLAR = frozenset(word for pair in _STEMMED_ANTONYMS for word in pair)


def _number(token: str) -> Decimal | None:
    if token in _NUMBER_WORDS:
        return Decimal(_NUMBER_WORDS[token])
    if not token[0].isdigit():
        return None
    try:
        return Decimal(token)
    except InvalidOperation:
        return None


def _quantities(tokens: list[str]) -> tuple[list[_Quantity], set[int]]:
    """Extract numeric slots and the token positions they consume."""
    found: list[_Quantity] = []
    used: set[int] = set()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in _COUNT_WORDS:
            value = Decimal(_COUNT_WORDS[token])
            found.append(_Quantity("count", value, value, False, False, None, None))
            used.add(index)
            index += 1
            continue
        money = token == "$" and index + 1 < len(tokens) and _number(tokens[index + 1]) is not None
        start = index + 1 if money else index
        low = _number(tokens[start]) if start < len(tokens) else None
        if low is None:
            index += 1
            continue
        end = start + 1
        high = low
        if end + 1 < len(tokens) and tokens[end] in {"to", "and"}:
            candidate = _number(tokens[end + 1])
            if candidate is not None and candidate >= low:
                high = candidate
                end += 2
        family, factor, business, approximate = "number", 1, False, False
        if money:
            family = "money"
        else:
            cursor = end
            if cursor < len(tokens) and tokens[cursor] in {"business", "calendar", "working"}:
                business = tokens[cursor] in {"business", "working"}
                cursor += 1
            if cursor < len(tokens) and tokens[cursor] in _UNIT_WORDS:
                family, factor, approximate = _UNIT_WORDS[tokens[cursor]]
                end = cursor + 1
            else:
                business = False
        before = tokens[max(0, index - 2):index]
        comparator = "<" if any(word in _LESS for word in before) else (
            ">" if any(word in _MORE for word in before) else None)
        anchor = None
        if family in {"duration", "hours", "minutes"} and end < len(tokens) and tokens[end] in _ANCHOR_LEADS:
            for look in tokens[end + 1:end + 5]:
                if look in _ANCHORS:
                    anchor = _ANCHORS[look]
                    break
                if look not in {"the", "your", "a", "an", "date", "of", "time"}:
                    break
        found.append(_Quantity(family, low * factor, high * factor, business and family == "duration",
                               approximate, comparator, anchor))
        used.update(range(index, end))
        index = end
    return found, used


def _content(tokens: list[str], skip: set[int]) -> list[str]:
    return [_stem(token) for position, token in enumerate(tokens)
            if position not in skip and token not in _STOPWORDS and _number(token) is None
            and token not in {"$", "%", ","} and token not in _UNIT_WORDS
            and token not in {"business", "calendar", "working"} and len(token) > 1]


def _negation_parity(tokens: list[str]) -> int:
    return sum(1 for token in tokens if token in _NEGATIONS) % 2


_WINDOW_CUES = frozenset({"if", "unless", "except", "provided", "only", "when", "whenever", "before", "after",
                          "over", "under", "above", "below", "least", "less", "more"})
_PERMISSION = frozenset({"can", "may", "allowed", "eligible", "able"})
_SUBJECT_END = frozenset({"is", "are", "can", "may", "will", "must", "should", "shall", "could", "would",
                          "do", "does", "require", "requires", "need", "needs", "have", "has"})


def _condition_windows(tokens: list[str], *, time_limits: bool) -> list[list[str]]:
    """Token windows introduced by a condition cue, ending at a comma or after ten tokens."""
    cues = _WINDOW_CUES | ({"within", "up"} if time_limits else frozenset())
    windows = []
    for position, token in enumerate(tokens):
        if token not in cues:
            continue
        window: list[str] = []
        for following in tokens[position + 1:position + 11]:
            if following == ",":
                break
            window.append(following)
        # "before/after" introduce a condition only with an explicit time ("before 2 pm");
        # "after we receive the return" is an anchor, not a restriction.
        if token in {"before", "after"} and (not window or (_number(window[0]) is None and window[0] != "$")):
            continue
        if window:
            windows.append(window)
    return windows


def _window_covered(window: list[str], claim: "_Clause") -> bool:
    quantities, used = _quantities(window)
    if any(_values_equal(item, other) for item in quantities for other in claim.quantities):
        return True
    content = set(_content(window, used))
    if not content:
        return not quantities
    return len(content & claim.content) / len(content) >= 0.75


def _subject_content(tokens: list[str]) -> set[str]:
    for position, token in enumerate(tokens[:12]):
        if token in _SUBJECT_END:
            return set(_content(tokens[:position], set()))
    return set()


@dataclass(frozen=True)
class _Clause:
    tokens: list[str]
    content: set[str]
    quantities: list[_Quantity]


def _clause(normalized: str) -> _Clause:
    tokens = _tokens(normalized)
    quantities, used = _quantities(tokens)
    return _Clause(tokens, set(_content(tokens, used)), quantities)


def _values_equal(left: _Quantity, right: _Quantity) -> bool:
    if left.family != right.family or left.business != right.business:
        return False
    if left.approximate or right.approximate:
        def close(a: Decimal, b: Decimal) -> bool:
            return abs(a - b) <= max(a, b) * Decimal("0.05")
        return close(left.low, right.low) and close(left.high, right.high)
    return left.low == right.low and left.high == right.high


def _comparators_compatible(left: _Quantity, right: _Quantity) -> bool:
    return left.comparator is None or right.comparator is None or left.comparator == right.comparator


class LexicalConsistencyBackend:
    """Deterministic number, unit, anchor, negation and coverage checks."""

    identity = "lexical-consistency-v1"

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        claim = _clause(_normalize(hypothesis))
        if not claim.content and not claim.quantities:
            return EntailmentScores(0.0, 1.0, 0.0, ("no_claim_content",))
        normalized_premise = _normalize(premise)
        clauses = [_clause(part) for part in _CLAUSE_SPLIT.split(normalized_premise) if part.strip()]
        clauses = [item for item in clauses if item.tokens]
        if not clauses:
            return EntailmentScores(0.0, 1.0, 0.0, ("empty_premise",))
        whole = _clause(normalized_premise)
        core = claim.content - _POLAR

        def alignment(item: _Clause) -> float:
            return len(core & item.content) / max(len(core), 1)

        best = max(clauses, key=alignment)
        aligned = alignment(best)
        covered = len(claim.content & whole.content)
        coverage = covered / max(len(claim.content), 1)
        signals: list[str] = []
        contradiction = 0.0
        unmatched_numbers = 0
        reference: list[_Clause] = []

        def raise_contradiction(signal: str, strength: float) -> None:
            nonlocal contradiction
            signals.append(signal)
            contradiction = max(contradiction, strength)

        topical = min(1.0, aligned + 0.2) * coverage * coverage
        for quantity in claim.quantities:
            local = [item for item in best.quantities if item.family == quantity.family]
            anywhere = [item for item in whole.quantities if item.family == quantity.family]
            exact = [(item, clause) for clause in clauses for item in clause.quantities
                     if _values_equal(item, quantity) and _comparators_compatible(item, quantity)]
            # A better-aligned clause stating a different compatible value wins
            # over an exact value that only appears in a less related clause,
            # unless the matching clause names claim terms the other lacks.
            exact = [(item, clause) for item, clause in exact
                     if not any(alignment(other) > alignment(clause)
                                and not (core & clause.content) - other.content
                                and any(candidate.family == quantity.family
                                        and _comparators_compatible(candidate, quantity)
                                        and not _values_equal(candidate, quantity)
                                        for candidate in other.quantities)
                                for other in clauses)]
            if exact:
                reference.extend(clause for _, clause in exact)
                match = exact[0][0]
                if quantity.anchor and match.anchor and quantity.anchor != match.anchor:
                    raise_contradiction(f"anchor_mismatch:{quantity.anchor}!={match.anchor}", 0.85 * topical)
                continue
            same_value = [item for item in anywhere
                          if _values_equal(item, quantity) and not _comparators_compatible(item, quantity)]
            unit_conflict = [item for item in anywhere if item.family == quantity.family
                             and item.business != quantity.business and item.low == quantity.low
                             and item.high == quantity.high]
            if same_value:
                raise_contradiction("comparator_mismatch", 0.85 * topical)
            elif unit_conflict:
                raise_contradiction("unit_mismatch", 0.9 * topical)
            elif [item for item in (local or anywhere) if item.business == quantity.business]:
                raise_contradiction(f"number_mismatch:{quantity.family}", (0.9 if local else 0.7) * topical)
            else:
                unmatched_numbers += 1
                signals.append(f"unstated_quantity:{quantity.family}")

        references = reference or [best]
        overlap = len(core & best.content)
        if (aligned >= 0.5 and overlap >= 2) or reference:
            claim_parity = _negation_parity(claim.tokens)
            if all(_negation_parity(item.tokens) != claim_parity for item in references):
                raise_contradiction("negation_flip", 0.85 * max(aligned, 0.5))
        if aligned >= 0.5 and overlap >= 2:
            universal_claim = any(token in _UNIVERSALS for token in claim.tokens)
            universal_premise = any(token in _UNIVERSALS for token in best.tokens)
            restricted = any(token in _CONDITION_CUES for token in best.tokens) or bool(
                best.content - claim.content)
            if universal_claim and not universal_premise and restricted:
                raise_contradiction("universal_overreach", 0.8 * aligned)
            permission = any(token in _PERMISSION for token in claim.tokens)
            dropped = [window for window in _condition_windows(best.tokens, time_limits=permission)
                       if not _window_covered(window, claim)]
            if dropped:
                raise_contradiction("condition_dropped", 0.6 * aligned)
            for left, right in _STEMMED_ANTONYMS:
                for mine, theirs in ((left, right), (right, left)):
                    if mine in claim.content and theirs in best.content and mine not in best.content:
                        raise_contradiction(f"antonym:{mine}/{theirs}", 0.8 * aligned)
        support_cap = 1.0
        subject = _subject_content(best.tokens)
        if len(subject) >= 2 and len(subject & claim.content) / len(subject) < 0.6:
            signals.append("subject_restriction_dropped")
            support_cap = min(support_cap, 0.5)
        for group in _STEMMED_CONTRASTS:
            claimed_terms = (claim.content & group) - whole.content
            policy_terms = (whole.content & group) - claim.content
            if claimed_terms and policy_terms:
                signals.append(f"contrast:{min(claimed_terms)}/{min(policy_terms)}")
                support_cap = min(support_cap, 0.2)
                contradiction = max(contradiction, 0.35 * aligned)

        total = len(claim.content) + unmatched_numbers * 2
        coverage_with_numbers = covered / total if total else 0.0
        if contradiction > 0:
            coverage_with_numbers = min(coverage_with_numbers, 0.5)
        entailment = (1.0 - contradiction) * min(coverage_with_numbers, support_cap)
        neutral = max(0.0, 1.0 - contradiction - entailment)
        signals.append(f"coverage:{covered}/{total}")
        return EntailmentScores(float(entailment), float(neutral), float(1.0 - entailment - neutral),
                                tuple(signals))


# ---------------------------------------------------------------------------
# Optional NLI backend
# ---------------------------------------------------------------------------


class NliEntailmentBackend:
    """Adapt a three-way NLI scorer such as :class:`grounded.modernbert.ModernBertScorer`.

    The scorer must expose ``score(evidence, claim) -> {"entailment": p,
    "neutral": p, "contradiction": p}``. Invalid outputs raise, which the stage
    converts to ``ABSTAIN``.
    """

    def __init__(self, scorer: Any, identity: str) -> None:
        if not callable(getattr(scorer, "score", None)):
            raise TypeError("The NLI scorer must provide score(evidence, claim).")
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("The NLI backend needs a stable identity.")
        self._scorer = scorer
        self._identity = identity

    @property
    def identity(self) -> str:
        return self._identity

    @classmethod
    def from_model_directory(cls, directory: str) -> "NliEntailmentBackend":
        from pathlib import Path

        from grounded.modernbert import MODEL_ID, REVISION, ModernBertScorer

        return cls(ModernBertScorer(Path(directory)), f"nli:{MODEL_ID}@{REVISION}")

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        raw = self._scorer.score(premise, hypothesis)
        if not isinstance(raw, Mapping) or set(raw) != set(LABELS):
            raise ValueError("The NLI scorer must return entailment, neutral and contradiction.")
        values = [raw[label] for label in LABELS]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               or not 0.0 <= value <= 1.0 for value in values):
            raise ValueError("The NLI scorer returned an invalid probability.")
        total = float(sum(values))
        if abs(total - 1.0) > 1e-3:
            raise ValueError("The NLI scorer probabilities do not sum to 1.")
        entailment, neutral, contradiction = (float(value) / total for value in values)
        neutral = max(0.0, 1.0 - entailment - contradiction)
        return EntailmentScores(entailment, neutral, contradiction, ("nli",))


# ---------------------------------------------------------------------------
# Report integration
# ---------------------------------------------------------------------------


def claim_blockers(claim: dict[str, Any]) -> list[str]:
    blockers = []
    if claim.get("claim_kind") != "factual_candidate":
        blockers.append("non_factual_claim")
    for reference in claim.get("context_references") or []:
        text = str(reference.get("text", "")).lower()
        if reference.get("kind") != "personal_reference" or text not in PARTICIPANT_REFERENCES:
            blockers.append("unresolved_context_reference")
            break
    return blockers


def apply_entailment_stage(report: dict[str, Any], stage: EntailmentStage) -> dict[str, Any]:
    """Return a copy of ``report`` with abstaining claims revisited by ``stage``.

    Paragraphs are taken from the report's exhaustive candidate retrieval; if
    retrieval was not complete, every claim keeps its existing verdict.
    """
    result: dict[str, Any] = json.loads(json.dumps(report))
    retrieval = next((claim["candidate_retrieval"] for claim in result["claims"]
                      if isinstance(claim.get("candidate_retrieval"), dict)), None)
    candidates: list[dict[str, Any]] = []
    complete = False
    if isinstance(retrieval, dict) and retrieval.get("status") == "complete":
        candidates = list(retrieval["candidates"])
        complete = len(candidates) == retrieval.get("total_clauses")
    paragraphs = [str(item["text"]) for item in candidates]
    for claim in result["claims"]:
        if claim.get("verdict") != "ABSTAIN" or not complete or not paragraphs:
            continue
        blockers = claim_blockers(claim)
        if "non_factual_claim" in blockers:
            continue
        decision = stage.decide(claim["text"], paragraphs, allow_support=not blockers)
        trace: dict[str, Any] = {
            "method": STAGE_VERSION, "backend": stage.backend.identity,
            "thresholds": asdict(stage.thresholds), "rules": list(decision.signals),
            "reason": decision.reason, "blockers": blockers,
            "paragraph_scores": list(decision.scores),
        }
        if decision.verdict == "ABSTAIN":
            claim["rule_trace"] = trace
            continue
        claim["verdict"] = decision.verdict
        claim["decided_by"] = f"{STAGE_VERSION}/{stage.backend.identity}"
        claim["rule_trace"] = trace
        if decision.confidence is not None:
            claim["confidence"] = round(min(max(decision.confidence, 0.0), 1.0), 6)
        if decision.paragraph_index is not None:
            source = candidates[decision.paragraph_index]
            claim["evidence"] = [{"clause": source["clause"], "role": "primary", "text": source["text"],
                                  "chars": source["chars"]}]
            claim.pop("no_evidence_reason", None)
        else:
            claim["evidence"] = []
            claim["no_evidence_reason"] = (
                f"No policy paragraph supports this claim; all {len(paragraphs)} paragraphs scored neutral "
                f"under {STAGE_VERSION}.")
    models = dict(result["provenance"].get("models") or {})
    models["entailment_stage"] = stage.identity
    result["provenance"]["models"] = models
    result["provenance"]["degraded"] = True
    result["report_id"] = "r_" + sha256(f"{report['report_id']}|{stage.identity}".encode("utf-8")).hexdigest()
    result["answer_verdict"] = aggregate_answer(result["claims"], result["missing_required_facts"])
    result["provenance"].pop("report_hash", None)
    result["provenance"]["report_hash"] = report_hash(result)
    validate_report(result)
    return result


class CoverageCheckedLexicalBackend(LexicalConsistencyBackend):
    """Reject inputs whose letters the English lexical tokenizer would drop.

    This is a representability check, not a language detector. It cannot distinguish
    English from ASCII-only text written in another language. Do not transliterate:
    losing diacritics or words silently could reverse the intended meaning.
    """

    identity = "lexical-consistency-v1-ascii-coverage-v2"

    def score(self, premise: str, hypothesis: str) -> EntailmentScores:
        for raw in (premise, hypothesis):
            letters = [char for char in unicodedata.normalize("NFKC", raw).lower() if char.isalpha()]
            if not letters or any(not ("a" <= char <= "z") for char in letters):
                raise UnsupportedLexicalText("The English lexical screen cannot represent all input letters.")
        return super().score(premise, hypothesis)


def lexical_screen_stage(*, legacy: bool = False) -> EntailmentStage:
    """New requests always use coverage checks; legacy is only for version-pinned replay."""
    backend = LexicalConsistencyBackend() if legacy else CoverageCheckedLexicalBackend()
    return EntailmentStage(backend, LEXICAL_THRESHOLDS, emit_support=False)


def screen_verified_report(report: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
    """Bound work before scoring; never silently return an unscreened result on overflow."""
    pending = [c for c in report["claims"]
               if c["verdict"] == "ABSTAIN" and c["claim_kind"] == "factual_candidate"]
    retrieval: dict[str, Any] = next((c["candidate_retrieval"] for c in report["claims"]
                      if isinstance(c.get("candidate_retrieval"), dict)), {})
    candidates = retrieval.get("candidates", []) if retrieval.get("status") == "complete" else []
    # Bound both the trace size and repeated tokenization of large source paragraphs/claims.
    pairs = len(pending) * len(candidates)
    chars = (len(pending) * sum(len(p["text"]) for p in candidates)
             + len(candidates) * sum(len(c["text"]) for c in pending))
    if pairs > 256 or chars > 250_000:
        raise ValueError("Entailment screen work budget exceeded; split the request for review.")
    return apply_entailment_stage(report, lexical_screen_stage(legacy=legacy))


def verify_with_entailment(answer: str, policy: str, question: str = "", *,
                           stage: EntailmentStage | None = None, **kwargs: Any) -> dict[str, Any]:
    """Run the deterministic verifier, then the fail-closed entailment stage (screen mode by default)."""
    from grounded.verifier import verify

    active = stage or EntailmentStage(LexicalConsistencyBackend(), LEXICAL_THRESHOLDS)  # screen mode
    return apply_entailment_stage(verify(answer, policy, question, **kwargs), active)


def main(argv: list[str] | None = None) -> int:
    """``python -m grounded.entailment --policy FILE --answer FILE [--decide] [--json]``."""
    import argparse
    from pathlib import Path
    import sys

    parser = argparse.ArgumentParser(prog="python -m grounded.entailment",
                                     description="Verify an answer with the entailment stage (screen mode).")
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--answer", required=True, type=Path)
    parser.add_argument("--decide", action="store_true",
                        help="Also emit SUPPORTED (decide mode). Measured unsafe passes; keep behind review.")
    parser.add_argument("--json", action="store_true", help="Print the full report.")
    args = parser.parse_args(argv)
    try:
        stage = EntailmentStage(LexicalConsistencyBackend(), LEXICAL_THRESHOLDS, emit_support=args.decide)
        report = verify_with_entailment(args.answer.read_text(encoding="utf-8"),
                                        args.policy.read_text(encoding="utf-8"), stage=stage)
    except (OSError, ValueError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 2
    if args.json:
        sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        return 0
    lines = [f"Verdict: {report['answer_verdict']} (stage {stage.mode} mode)"]
    for claim in report["claims"]:
        lines.append(f"- {claim['verdict']}: {claim['text'].strip()}")
        if claim.get("decided_by"):
            lines.append(f"  decided by {claim['decided_by']}")
        for item in claim["evidence"][:1]:
            lines.append(f"  evidence: {item['text'].strip()}")
        rules = (claim.get("rule_trace") or {}).get("rules") or []
        signals = [rule for rule in rules if isinstance(rule, str) and not rule.startswith("coverage:")]
        if signals:
            lines.append(f"  signals: {', '.join(signals)}")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
