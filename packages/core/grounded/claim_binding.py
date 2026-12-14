"""Validation and exact matching for reviewer-authored claim phrase bindings."""

from functools import lru_cache
from importlib.resources import files
import json
import re
import unicodedata
from typing import Any, cast

from jsonschema import Draft202012Validator


@lru_cache(maxsize=1)
def _registry_schema() -> dict[str, Any]:
    value = json.loads(files("grounded").joinpath("claim-diagnostic.schema.json").read_text(encoding="utf-8"))
    return cast(dict[str, Any], value)


def normalize_bound_phrase(value: str) -> str:
    """Canonicalize only Unicode form, case, and whitespace; do not fuzzy-match."""
    normalized = unicodedata.normalize("NFC", value).casefold()
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", normalized)).strip()


def _registry_groups(registry: dict[str, Any]) -> list[dict[str, Any]]:
    groups = [registry]
    should_mention = registry.get("should_mention")
    if isinstance(should_mention, dict):
        groups.append(should_mention)
    alternatives = registry.get("alternatives", [])
    if isinstance(alternatives, list):
        groups.extend(item for item in alternatives if isinstance(item, dict))
    return groups


def validate_claim_binding_references(rule_set: dict[str, Any]) -> list[str]:
    """Check exact phrase uniqueness and that mapped registry references are in scope."""
    bindings = rule_set.get("claim_bindings", [])
    if not isinstance(bindings, list):
        return ["claim_bindings must be an array."]

    errors: list[str] = []
    binding_ids: set[str] = set()
    phrases: set[str] = set()
    mention_definitions: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    mention_ids_by_rule: dict[str, str] = {}
    rules = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    for index, binding in enumerate(bindings):
        location = f"claim_bindings[{index}]"
        binding_id, phrase = binding["binding_id"], binding["phrase"]
        if binding_id in binding_ids:
            errors.append(f"{location}: binding IDs must be unique.")
        binding_ids.add(binding_id)
        normalized = normalize_bound_phrase(phrase)
        if not normalized:
            errors.append(f"{location}: phrase must contain a non-whitespace character.")
        if normalized in phrases:
            errors.append(f"{location}: exact phrases must be unique after Unicode, case, and whitespace normalization.")
        phrases.add(normalized)

        claim = binding["claim"]
        scope = (claim["subject"], claim["action"], claim["object"])
        relevant = {rule["rule_id"]: rule for rule in rules.values()
                    if (rule["subject"], rule["action"], rule["object"]) == scope}
        if not any(rule["kind"] == "PERMISSION" for rule in relevant.values()):
            errors.append(f"{location}: structured claim must match an action scope with an active permission rule.")

        registry = binding["registry"]
        schema_errors = list(Draft202012Validator(_registry_schema()).iter_errors(registry))
        if schema_errors:
            first = sorted(schema_errors, key=lambda error: list(map(str, error.absolute_path)))[0]
            path = ".".join(map(str, first.absolute_path)) or "registry"
            errors.append(f"{location}: invalid registry at {path}: {first.message}")
            continue

        seen_required_mentions: set[str] = set()
        for mention in registry.get("must_mention", []):
            mention_id = mention["id"]
            rule_id = mention["rule_id"]
            rule = rules.get(rule_id)
            normalized_phrases = tuple(sorted({normalize_bound_phrase(item) for item in mention["phrases"]}))
            if not all(normalized_phrases):
                errors.append(f"{location}: required-mention phrase variants must contain non-whitespace text.")
            if len(normalized_phrases) != len(mention["phrases"]):
                errors.append(f"{location}: required-mention phrase variants must be unique after normalization.")
            if mention_id in seen_required_mentions:
                errors.append(f"{location}: required-mention IDs must be unique within a registry.")
            seen_required_mentions.add(mention_id)
            if (rule is None or rule["kind"] != "OBLIGATION" or rule["conditions"] or
                    rule.get("applies_to", {}) or rule["exceptions"] or rule["overridden_by"] or
                    len(rule["source"]) != 1):
                errors.append(
                    f"{location}: required mention {mention_id!r} must reference one unconditional, unlinked OBLIGATION rule with one source clause."
                )
                continue
            review = rule["review"]
            if (review["status"] != "approved" or len(review["by"]) < 2 or
                    len(set(review["by"])) != len(review["by"])):
                errors.append(
                    f"{location}: required mention {mention_id!r} needs an obligation rule approved by two distinct reviewers."
                )
            definition = (rule_id, normalize_bound_phrase(mention["fact"]), normalized_phrases)
            previous_id = mention_ids_by_rule.get(rule_id)
            if previous_id is not None and previous_id != mention_id:
                errors.append(f"{location}: an obligation rule must use one stable required-mention ID across bindings.")
            mention_ids_by_rule[rule_id] = mention_id
            previous = mention_definitions.get(mention_id)
            if previous is not None and previous != definition:
                errors.append(f"{location}: required mention ID {mention_id!r} has inconsistent definitions across bindings.")
            mention_definitions[mention_id] = definition

        registered_rule_ids = {mention["rule_id"] for mention in registry.get("must_mention", [])}
        for rule_id, rule in relevant.items():
            if (rule["kind"] == "OBLIGATION" and not rule["conditions"]
                    and not rule.get("applies_to", {}) and not rule["exceptions"]
                    and not rule["overridden_by"] and len(rule["source"]) == 1
                    and rule_id not in registered_rule_ids):
                errors.append(
                    f"{location}: unconditional obligation {rule_id!r} in the claim scope must be registered in must_mention."
                )

        for alternative in registry.get("alternatives", []):
            if not alternative.get("conditions") and not alternative.get("segments"):
                errors.append(f"{location}: each required-fact alternative must contain a condition or segment reference.")

        for group in _registry_groups(registry):
            seen_conditions: set[tuple[str, int]] = set()
            for reference in group.get("conditions", []):
                rule_id, condition_index = reference["rule_id"], reference["condition_index"]
                rule = relevant.get(rule_id)
                key = (rule_id, condition_index)
                if (key in seen_conditions or type(condition_index) is not int or rule is None or
                        rule["kind"] != "PERMISSION" or condition_index >= len(rule["conditions"])):
                    errors.append(f"{location}: registry condition reference is duplicated or outside the mapped permission scope.")
                    continue
                seen_conditions.add(key)
            for reference in group.get("segments", []):
                rule = relevant.get(reference["rule_id"])
                if (rule is None or rule["kind"] != "PERMISSION" or
                        reference["variable"] not in rule.get("applies_to", {})):
                    errors.append(f"{location}: registry segment reference is outside the mapped permission scope.")

        mandatory_conditions = {(item["rule_id"], item["condition_index"])
                                for item in registry["conditions"]}
        mandatory_segments = {(item["rule_id"], item["variable"])
                              for item in registry.get("segments", [])}
        advisory = registry.get("should_mention", {})
        advisory_conditions = {(item["rule_id"], item["condition_index"])
                               for item in advisory.get("conditions", [])}
        advisory_segments = {(item["rule_id"], item["variable"])
                             for item in advisory.get("segments", [])}
        if mandatory_conditions & advisory_conditions:
            errors.append(f"{location}: a condition cannot be both mandatory and advisory.")
        if mandatory_segments & advisory_segments:
            errors.append(f"{location}: a segment cannot be both mandatory and advisory.")

        reachable: set[str] = set()
        pending = [rule_id for rule_id, rule in relevant.items() if rule["kind"] == "PERMISSION"
                   for rule_id in rule["exceptions"]]
        while pending:
            rule_id = pending.pop()
            if rule_id in reachable or rule_id not in relevant:
                continue
            reachable.add(rule_id)
            pending.extend(relevant[rule_id]["exceptions"])
        if not set(registry["exception_ids"]).issubset(reachable):
            errors.append(f"{location}: required exceptions must be linked to a permission in the mapped action scope.")
    return errors
