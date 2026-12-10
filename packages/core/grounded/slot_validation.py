"""Compare caller-bound duration predicates over nonnegative whole days."""

from typing import Any

_OPERATORS = {"<", "<=", ">", ">=", "=="}
_UNITS = {"calendar_day", "business_day"}
_MAX_VALUE = 1_000_000_000_000


def _validate(slot: dict[str, Any], name: str) -> None:
    if not isinstance(slot, dict):
        raise ValueError(f"{name} must be a duration predicate object.")
    common = {"variable", "unit", "comparator", "anchor"}
    keys = set(slot)
    if keys not in (common | {"value"}, common | {"range"}):
        raise ValueError(f"{name} must contain exactly one of value or range, plus variable, unit, comparator and anchor.")
    if not isinstance(slot["variable"], str) or not slot["variable"].strip():
        raise ValueError(f"{name} variable must be a nonempty string.")
    if not isinstance(slot["unit"], str) or slot["unit"] not in _UNITS:
        raise ValueError(f"{name} unit must be calendar_day or business_day.")
    if slot["comparator"] is not None and (not isinstance(slot["comparator"], str) or slot["comparator"] not in _OPERATORS):
        raise ValueError(f"{name} comparator is not supported.")
    if slot["anchor"] is not None and (not isinstance(slot["anchor"], str) or not slot["anchor"].strip()):
        raise ValueError(f"{name} anchor must be a nonempty string or null.")
    if "range" in slot:
        values = slot["range"]
        if (not isinstance(values, (list, tuple)) or len(values) != 2
                or any(type(value) is not int or not 0 <= value <= _MAX_VALUE for value in values)
                or values[0] > values[1]):
            raise ValueError(f"{name} range must contain two ordered nonnegative integers within the supported range.")
        if slot["comparator"] is not None:
            raise ValueError(f"{name} range predicates must use a null comparator.")
    elif type(slot["value"]) is not int or not 0 <= slot["value"] <= _MAX_VALUE:
        raise ValueError(f"{name} value must be a nonnegative integer within the supported range.")


def _interval(slot: dict[str, Any]) -> tuple[int, int | None]:
    if "range" in slot:
        return slot["range"][0], slot["range"][1]
    value, operator = slot["value"], slot["comparator"]
    if operator == "<":
        return 0, value - 1
    if operator == "<=":
        return 0, value
    if operator == ">":
        return value + 1, None
    if operator == ">=":
        return value, None
    return value, value


def compare_durations(claim: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    """Determine whether one caller-bound day predicate is contained in another.

    This checks sets of whole-day values, not the meaning or binding of text.
    Different clocks and calendar bases are not converted without context.
    """
    _validate(claim, "Claim")
    _validate(policy, "Policy")
    result = {"schema_version": "0.1", "domain": "nonnegative_whole_days", "binding_verified": False,
              "claim": claim, "policy": policy, "counterexample": None}
    differences = [key for key in ("variable", "unit", "anchor")
                   if claim[key] is not None and policy[key] is not None and claim[key] != policy[key]]
    if differences:
        return {**result, "status": "INCOMPARABLE", "differences": differences}
    if any(slot["anchor"] is None for slot in (claim, policy)) or any(
        slot["comparator"] is None and "range" not in slot for slot in (claim, policy)
    ):
        return {**result, "status": "INCOMPLETE", "reason": "Both predicates need explicit anchors and scalar comparators or closed ranges."}
    claim_low, claim_high = _interval(claim)
    policy_low, policy_high = _interval(policy)
    if claim_high is not None and claim_high < claim_low:
        return {**result, "status": "INCONSISTENT_CLAIM", "reason": "The claim predicate has no nonnegative whole-day values."}
    if policy_high is not None and policy_high < policy_low:
        return {**result, "status": "INCONSISTENT_POLICY", "reason": "The policy predicate has no nonnegative whole-day values."}
    witness = None
    if claim_low < policy_low:
        witness = claim_low
    elif policy_high is not None and (claim_high is None or claim_high > policy_high):
        witness = max(claim_low, policy_high + 1)
    if witness is None:
        return {**result, "status": "CONTAINED"}
    return {**result, "status": "COUNTEREXAMPLE", "counterexample": {"value": witness, "unit": claim["unit"], "anchor": claim["anchor"]}}
