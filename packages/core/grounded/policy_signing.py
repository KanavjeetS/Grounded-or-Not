"""Create and verify signed, immutable policy publication envelopes.

Private keys stay with external reviewer tooling. This package prepares the
exact approval message and verifies signatures against a caller-trusted keyring.
"""

from base64 import b64decode, b64encode
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
import json
import re
from typing import Any, cast

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from jsonschema import Draft202012Validator, FormatChecker

from grounded.rule_validation import validate_rule_set
from grounded.merkle import merkle_root


_KEYRING_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["reviewers"], "additionalProperties": False,
    "properties": {
        "reviewers": {
            "type": "object", "minProperties": 2,
            "propertyNames": {"type": "string", "minLength": 1, "pattern": r"\S"},
            "additionalProperties": {"type": "string", "minLength": 1},
        },
    },
}
_APPROVALS_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["schema_version", "bundle_hash", "merkle_root", "approvals"],
    "properties": {
        "schema_version": {"const": "0.1"},
        "bundle_hash": {"type": "string", "pattern": r"^sha256:[0-9a-f]{64}$"},
        "merkle_root": {"type": "string", "pattern": r"^sha256:[0-9a-f]{64}$"},
        "approvals": {
            "type": "array", "minItems": 2,
            "items": {
                "type": "object", "required": ["reviewer_id", "signature"],
                "properties": {
                    "reviewer_id": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    "signature": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
    },
    "additionalProperties": False,
}
_LEGACY_APPROVALS_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["schema_version", "bundle_hash", "approvals"],
    "properties": {
        "schema_version": {"const": "0.1"},
        "bundle_hash": {"type": "string", "pattern": r"^sha256:[0-9a-f]{64}$"},
        "approvals": _APPROVALS_SCHEMA["properties"]["approvals"],
    },
    "additionalProperties": False,
}
_HASH_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


@lru_cache(maxsize=3)
def _publication_schema(version: str = "1.2") -> dict[str, Any]:
    if not isinstance(version, str) or version not in {"1.0", "1.1", "1.2"}:
        raise ValueError(f"Unsupported publication schema version {version!r}.")
    filename = {
        "1.0": "policy-publication-v1.0.schema.json",
        "1.1": "policy-publication-v1.1.schema.json",
        "1.2": "policy-publication.schema.json",
    }[version]
    value = json.loads(files("grounded").joinpath(filename).read_text(encoding="utf-8"))
    return cast(dict[str, Any], value)


def canonical_bundle_bytes(
    snapshot: dict[str, Any], rule_set: dict[str, Any], as_of: str | None = None, *,
    require_source_coverage_review: bool = False,
) -> bytes:
    """Return RFC 8785 bytes for the exact snapshot, rules, and effective date."""
    issues = validate_rule_set(snapshot, rule_set, as_of=as_of, for_publication=True,
                               require_source_coverage_review=require_source_coverage_review)
    if issues:
        raise ValueError("Policy is not ready for signed publication: " + " ".join(issues))
    try:
        return rfc8785.dumps({"schema_version": "1.0", "snapshot": snapshot, "rules": rule_set, "as_of": as_of})
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Policy bundle cannot be represented as canonical JSON.") from error


def approval_message(bundle_hash: str, root: str | None = None) -> bytes:
    """Return the domain-separated reviewer message for the selected envelope version."""
    if not _HASH_PATTERN.fullmatch(bundle_hash):
        raise ValueError("Bundle hash must be a lowercase SHA-256 identifier.")
    message: dict[str, str] = {"purpose": "grounded-policy-approval-v1", "bundle_hash": bundle_hash}
    if root is not None:
        if not _HASH_PATTERN.fullmatch(root):
            raise ValueError("Merkle root must be a lowercase SHA-256 identifier.")
        message["merkle_root"] = root
    return rfc8785.dumps(message)


def prepare_approval(
    snapshot: dict[str, Any], rule_set: dict[str, Any], as_of: str | None = None, *,
    require_source_coverage_review: bool = False,
) -> dict[str, str]:
    canonical = canonical_bundle_bytes(
        snapshot, rule_set, as_of, require_source_coverage_review=require_source_coverage_review,
    )
    bundle_hash = "sha256:" + sha256(canonical).hexdigest()
    root = merkle_root(snapshot, rule_set)
    return {"bundle_hash": bundle_hash, "merkle_root": root,
            "message_base64": b64encode(approval_message(bundle_hash, root)).decode("ascii")}


def _validate_object(schema: dict[str, Any], value: object, label: str) -> dict[str, Any]:
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(value))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid {label} at {location}: {error.message}")
    return cast(dict[str, Any], value)


def _verify_approvals(
    bundle_hash: str, root: str | None, approvals: object, keyring: object, rule_set: dict[str, Any],
) -> list[dict[str, str]]:
    schema = _APPROVALS_SCHEMA if root is not None else _LEGACY_APPROVALS_SCHEMA
    approval_document = _validate_object(schema, approvals, "approval document")
    trust = _validate_object(_KEYRING_SCHEMA, keyring, "reviewer keyring")
    if approval_document["bundle_hash"] != bundle_hash or (root is not None and approval_document["merkle_root"] != root):
        raise ValueError("Approval signatures are for a different policy bundle.")
    reviewers = trust["reviewers"]
    seen: set[str] = set()
    verified: list[dict[str, str]] = []
    message = approval_message(bundle_hash, root)
    for entry in approval_document["approvals"]:
        reviewer_id = entry["reviewer_id"]
        if reviewer_id in seen:
            raise ValueError(f"Duplicate approval from reviewer {reviewer_id!r}.")
        seen.add(reviewer_id)
        encoded_key = reviewers.get(reviewer_id)
        if not isinstance(encoded_key, str):
            raise ValueError(f"Reviewer {reviewer_id!r} is not present in the trusted keyring.")
        try:
            public_key_bytes = b64decode(encoded_key, validate=True)
            signature = b64decode(entry["signature"], validate=True)
            public_key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
            public_key.verify(signature, message)
        except (ValueError, TypeError, InvalidSignature) as error:
            raise ValueError(f"Invalid Ed25519 approval from reviewer {reviewer_id!r}.") from error
        if len(signature) != 64:
            raise ValueError(f"Invalid Ed25519 signature length for reviewer {reviewer_id!r}.")
        verified.append({"reviewer_id": reviewer_id, "signature": entry["signature"]})

    if len(verified) < 2:
        raise ValueError("At least two distinct reviewer signatures are required.")
    signers = {entry["reviewer_id"] for entry in verified}
    for rule in rule_set["rules"]:
        missing = sorted(signers - set(rule["review"]["by"]))
        if missing:
            raise ValueError(f"Rule {rule['rule_id']!r} is not approved by signing reviewer(s): {', '.join(missing)}.")
    for binding in rule_set.get("claim_bindings", []):
        missing = sorted(signers - set(binding["review"]["by"]))
        if missing:
            raise ValueError(
                f"Claim phrase binding {binding['binding_id']!r} is not approved by signing reviewer(s): "
                f"{', '.join(missing)}."
            )
    for review in rule_set.get("source_coverage_reviews", []):
        reviewers = set(review["review"]["by"])
        missing = sorted(signers - reviewers)
        extra = sorted(reviewers - signers)
        if missing or extra:
            detail = []
            if missing:
                detail.append(f"missing signing reviewer(s): {', '.join(missing)}")
            if extra:
                detail.append(f"non-signing reviewer(s): {', '.join(extra)}")
            raise ValueError(
                f"Source coverage review for clause {review['clause_id']!r} must list exactly the publication signers "
                f"({'; '.join(detail)})."
            )
    return sorted(verified, key=lambda item: item["reviewer_id"])


def create_publication(
    snapshot: dict[str, Any], rule_set: dict[str, Any], approvals: object,
    keyring: object, as_of: str | None = None, *, require_source_coverage_review: bool = False,
) -> dict[str, Any]:
    """Build a signed publication envelope after readiness and signature checks."""
    bundle_hash = "sha256:" + sha256(canonical_bundle_bytes(
        snapshot, rule_set, as_of, require_source_coverage_review=require_source_coverage_review,
    )).hexdigest()
    root = merkle_root(snapshot, rule_set)
    verified = _verify_approvals(bundle_hash, root, approvals, keyring, rule_set)
    artifact: dict[str, Any] = {
        "schema_version": "1.2", "status": "published", "bundle_hash": bundle_hash, "merkle_root": root,
        "snapshot": snapshot, "rules": rule_set, "as_of": as_of, "approvals": verified,
    }
    try:
        artifact["publication_hash"] = "sha256:" + sha256(rfc8785.dumps(artifact)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Publication artifact cannot be represented as canonical JSON.") from error
    _validate_object(_publication_schema(), artifact, "publication artifact")
    return artifact


def verify_publication(artifact: object, keyring: object) -> dict[str, Any]:
    """Verify bundle identity, publication identity, readiness, and signatures."""
    if not isinstance(artifact, dict):
        raise ValueError("Invalid publication artifact at root: expected an object.")
    version = artifact.get("schema_version")
    if not isinstance(version, str) or version not in {"1.0", "1.1", "1.2"}:
        raise ValueError("Expected a supported version 1.0, 1.1, or 1.2 published policy artifact.")
    artifact = _validate_object(_publication_schema(version), artifact, "publication artifact")
    expected_fields = {"schema_version", "status", "bundle_hash", "snapshot", "rules", "as_of", "approvals", "publication_hash"}
    if version in {"1.1", "1.2"}:
        expected_fields.add("merkle_root")
    if set(artifact) != expected_fields:
        raise ValueError("Published artifact has an invalid root object or fields.")
    if artifact["schema_version"] != version or artifact["status"] != "published":
        raise ValueError(f"Expected a version {version} published policy artifact.")
    claimed_publication_hash = artifact["publication_hash"]
    if not isinstance(claimed_publication_hash, str) or not _HASH_PATTERN.fullmatch(claimed_publication_hash):
        raise ValueError("Published artifact has an invalid publication hash.")
    unsigned_artifact = {key: value for key, value in artifact.items() if key != "publication_hash"}
    try:
        actual_publication_hash = "sha256:" + sha256(rfc8785.dumps(unsigned_artifact)).hexdigest()
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Published artifact cannot be represented as canonical JSON.") from error
    if actual_publication_hash != claimed_publication_hash:
        raise ValueError("Published artifact integrity check failed.")
    snapshot, rule_set = artifact["snapshot"], artifact["rules"]
    if not isinstance(snapshot, dict) or not isinstance(rule_set, dict):
        raise ValueError("Published artifact needs snapshot and rule-set objects.")
    as_of = artifact["as_of"]
    if as_of is not None and not isinstance(as_of, str):
        raise ValueError("Published artifact as_of must be a string or null.")
    bundle_hash = "sha256:" + sha256(canonical_bundle_bytes(snapshot, rule_set, as_of)).hexdigest()
    if bundle_hash != artifact["bundle_hash"]:
        raise ValueError("Published policy bundle hash does not match its content.")
    root = merkle_root(snapshot, rule_set, include_claim_bindings=version == "1.2") if version != "1.0" else None
    if version != "1.0" and root != artifact["merkle_root"]:
        raise ValueError("Published policy Merkle root does not match its authenticated leaves.")
    verified = _verify_approvals(
        bundle_hash,
        root,
        ({"schema_version": "0.1", "bundle_hash": bundle_hash, "merkle_root": root, "approvals": artifact["approvals"]}
         if root is not None else {"schema_version": "0.1", "bundle_hash": bundle_hash, "approvals": artifact["approvals"]}),
        keyring,
        rule_set,
    )
    return {
        "schema_version": "0.1", "valid": True, "publication_hash": actual_publication_hash,
        "bundle_hash": bundle_hash, "merkle_root": root, "snapshot_id": snapshot["snapshot_id"],
        "reviewers": [entry["reviewer_id"] for entry in verified], "as_of": as_of,
    }
