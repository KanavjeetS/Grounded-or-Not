"""Domain-separated Merkle roots and inclusion proofs for policy leaves."""

from hashlib import sha256
import re
from typing import Any

import rfc8785


_HASH_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


def _entries(
    snapshot: dict[str, Any], rule_set: dict[str, Any], *, include_claim_bindings: bool = True,
) -> list[dict[str, Any]]:
    entries = [
        {"kind": "clause", "id": clause["clause_id"], "value": clause}
        for clause in snapshot["clauses"]
    ] + [
        {"kind": "rule", "id": rule["rule_id"], "value": rule}
        for rule in rule_set["rules"]
    ]
    if include_claim_bindings:
        entries.extend(
            {"kind": "claim_binding", "id": binding["binding_id"], "value": binding}
            for binding in rule_set.get("claim_bindings", [])
        )
    entries.sort(key=lambda item: (item["kind"], item["id"]))
    keys = [(item["kind"], item["id"]) for item in entries]
    if len(keys) != len(set(keys)):
        raise ValueError("Merkle policy leaf identifiers must be unique within each kind.")
    if not entries:
        raise ValueError("Merkle policy trees require at least one clause, rule, or claim binding.")
    return entries


def _leaf_hash(entry: dict[str, Any]) -> bytes:
    return sha256(b"\x00" + rfc8785.dumps(entry)).digest()


def _parent_hash(left: bytes, right: bytes) -> bytes:
    return sha256(b"\x01" + left + right).digest()


def _levels(entries: list[dict[str, Any]]) -> list[list[bytes]]:
    levels = [[_leaf_hash(entry) for entry in entries]]
    while len(levels[-1]) > 1:
        current = levels[-1]
        levels.append([
            _parent_hash(current[index], current[index + 1] if index + 1 < len(current) else current[index])
            for index in range(0, len(current), 2)
        ])
    return levels


def merkle_root(
    snapshot: dict[str, Any], rule_set: dict[str, Any], *, include_claim_bindings: bool = True,
) -> str:
    """Hash sorted clause, rule, and claim-binding leaves using RFC 8785 and domain-separated nodes."""
    entries = _entries(snapshot, rule_set, include_claim_bindings=include_claim_bindings)
    return "sha256:" + _levels(entries)[-1][0].hex()


def create_inclusion_proof(
    snapshot: dict[str, Any], rule_set: dict[str, Any], kind: str, item_id: str, *,
    include_claim_bindings: bool = True,
) -> dict[str, Any]:
    """Create a proof for one complete clause, rule, or claim-binding object."""
    entries = _entries(snapshot, rule_set, include_claim_bindings=include_claim_bindings)
    try:
        index = next(i for i, entry in enumerate(entries) if entry["kind"] == kind and entry["id"] == item_id)
    except StopIteration as error:
        raise ValueError(f"No {kind} with identifier {item_id!r} exists in this policy tree.") from error
    levels = _levels(entries)
    cursor = index
    siblings: list[dict[str, str]] = []
    for level in levels[:-1]:
        sibling_index = cursor ^ 1
        sibling = level[sibling_index] if sibling_index < len(level) else level[cursor]
        siblings.append({"side": "left" if cursor % 2 else "right", "hash": "sha256:" + sibling.hex()})
        cursor //= 2
    return {
        "schema_version": "0.1", "kind": kind, "item_id": item_id, "leaf": entries[index],
        "leaf_index": index, "leaf_count": len(entries), "siblings": siblings,
        "merkle_root": "sha256:" + levels[-1][0].hex(),
    }


def verify_inclusion_proof(proof: object, expected_root: str) -> bool:
    """Verify a leaf proof against a separately trusted Merkle root."""
    if not isinstance(proof, dict) or set(proof) != {
        "schema_version", "kind", "item_id", "leaf", "leaf_index", "leaf_count", "siblings", "merkle_root",
    }:
        raise ValueError("Merkle inclusion proof has an invalid root object or fields.")
    if proof["schema_version"] != "0.1" or proof["kind"] not in {"clause", "rule", "claim_binding"}:
        raise ValueError("Merkle inclusion proof has an unsupported schema version or leaf kind.")
    if not isinstance(expected_root, str) or not _HASH_PATTERN.fullmatch(expected_root):
        raise ValueError("Expected Merkle root must be a lowercase SHA-256 identifier.")
    if proof["merkle_root"] != expected_root:
        raise ValueError("Merkle inclusion proof names a different root.")
    leaf = proof["leaf"]
    if (
        not isinstance(leaf, dict) or set(leaf) != {"kind", "id", "value"}
        or leaf["kind"] != proof["kind"] or leaf["id"] != proof["item_id"]
        or not isinstance(leaf["id"], str)
    ):
        raise ValueError("Merkle proof leaf does not match its declared kind and identifier.")
    identifier_field = {"clause": "clause_id", "rule": "rule_id", "claim_binding": "binding_id"}[proof["kind"]]
    if not isinstance(leaf["value"], dict) or leaf["value"].get(identifier_field) != proof["item_id"]:
        raise ValueError("Merkle proof leaf value does not match its declared identifier.")
    index, count, siblings = proof["leaf_index"], proof["leaf_count"], proof["siblings"]
    if type(index) is not int or type(count) is not int or count < 1 or index < 0 or index >= count:
        raise ValueError("Merkle proof leaf index or count is invalid.")
    if not isinstance(siblings, list):
        raise ValueError("Merkle proof siblings must be an array.")
    required_levels = 0
    level_count = count
    while level_count > 1:
        required_levels += 1
        level_count = (level_count + 1) // 2
    if len(siblings) != required_levels:
        raise ValueError("Merkle proof has an incorrect number of sibling hashes.")

    current = _leaf_hash(leaf)
    cursor, level_count = index, count
    for sibling in siblings:
        if not isinstance(sibling, dict) or set(sibling) != {"side", "hash"}:
            raise ValueError("Merkle proof sibling has an invalid structure.")
        side, encoded_hash = sibling["side"], sibling["hash"]
        if not isinstance(encoded_hash, str) or not _HASH_PATTERN.fullmatch(encoded_hash):
            raise ValueError("Merkle proof sibling must be a lowercase SHA-256 identifier.")
        expected_side = "left" if cursor % 2 else "right"
        duplicated_final = level_count % 2 == 1 and cursor == level_count - 1
        if duplicated_final and side != "right":
            raise ValueError("The duplicated final Merkle node must be its own right sibling.")
        if side != expected_side:
            raise ValueError("Merkle proof sibling direction is inconsistent with its leaf index.")
        sibling_hash = bytes.fromhex(encoded_hash.removeprefix("sha256:"))
        if duplicated_final and sibling_hash != current:
            raise ValueError("The duplicated final Merkle node must repeat its own hash.")
        current = _parent_hash(sibling_hash, current) if side == "left" else _parent_hash(current, sibling_hash)
        cursor //= 2
        level_count = (level_count + 1) // 2
    return "sha256:" + current.hex() == expected_root
