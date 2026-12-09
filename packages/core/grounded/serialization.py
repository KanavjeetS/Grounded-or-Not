"""Strict readers for user-supplied structured data."""

import json
from typing import Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate object keys instead of silently keeping the last value."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON object key: {key!r}.")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    """Reject NaN and Infinity, which are outside the JSON data model."""
    raise ValueError(f"Invalid JSON numeric constant: {value}.")


def load_json(stream: str | bytes) -> Any:
    """Load strict JSON and reject duplicate keys and non-standard constants."""
    return json.loads(stream, object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant)


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate keys in explicit mappings."""

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> Any:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml(stream: str | bytes) -> Any:
    """Load YAML safely and reject duplicate explicit keys at every depth."""
    return yaml.load(stream, Loader=_UniqueKeySafeLoader)
