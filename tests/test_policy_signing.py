from base64 import b64decode, b64encode
from copy import deepcopy
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from fastapi.testclient import TestClient

from grounded.api import app
from grounded.policy import compile_text_policies
from grounded.policy_signing import create_publication, prepare_approval, verify_publication


@pytest.fixture
def signed_policy_case():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rule_set = deepcopy(json.loads((base / "rules.json").read_text(encoding="utf-8")))
    reviewer_ids = ["reviewer-a", "reviewer-b"]
    for rule in rule_set["rules"]:
        rule["review"] = {"status": "approved", "by": reviewer_ids.copy()}
    private_keys = {reviewer_id: Ed25519PrivateKey.generate() for reviewer_id in reviewer_ids}
    keyring = {
        "reviewers": {
            reviewer_id: b64encode(key.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw,
            )).decode("ascii")
            for reviewer_id, key in private_keys.items()
        },
    }
    prepared = prepare_approval(snapshot, rule_set)
    message = b64decode(prepared["message_base64"], validate=True)
    approvals = {
        "schema_version": "0.1",
        "bundle_hash": prepared["bundle_hash"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    return snapshot, rule_set, keyring, approvals


def test_signed_publication_verifies_against_trusted_reviewer_keys(signed_policy_case):
    snapshot, rule_set, keyring, approvals = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)

    verified = verify_publication(artifact, keyring)

    assert verified["valid"] is True
    assert verified["bundle_hash"] == artifact["bundle_hash"]
    assert verified["reviewers"] == ["reviewer-a", "reviewer-b"]


def test_publication_rejects_content_tampering(signed_policy_case):
    snapshot, rule_set, keyring, approvals = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)
    tampered = deepcopy(artifact)
    tampered["rules"]["rules"][0]["conditions"][0]["value"] += 1

    with pytest.raises(ValueError, match="publication hash|bundle hash|integrity"):
        verify_publication(tampered, keyring)


def test_publication_rejects_invalid_or_duplicate_signatures(signed_policy_case):
    snapshot, rule_set, keyring, approvals = signed_policy_case
    invalid = deepcopy(approvals)
    invalid["approvals"][0]["signature"] = b64encode(bytes(64)).decode("ascii")
    with pytest.raises(ValueError, match="Invalid Ed25519 approval"):
        create_publication(snapshot, rule_set, invalid, keyring)

    duplicate = deepcopy(approvals)
    duplicate["approvals"][1]["reviewer_id"] = duplicate["approvals"][0]["reviewer_id"]
    with pytest.raises(ValueError, match="Duplicate approval"):
        create_publication(snapshot, rule_set, duplicate, keyring)


def test_publication_requires_signing_reviewers_on_every_rule(signed_policy_case):
    snapshot, rule_set, keyring, approvals = signed_policy_case
    rule_set["rules"][0]["review"]["by"] = ["reviewer-a", "reviewer-c"]
    prepared = prepare_approval(snapshot, rule_set)
    approvals["bundle_hash"] = prepared["bundle_hash"]
    message = b64decode(prepared["message_base64"], validate=True)
    approvals["approvals"] = [
        {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
        for reviewer_id, key in (
            ("reviewer-a", Ed25519PrivateKey.from_private_bytes(bytes(32))),
            ("reviewer-b", Ed25519PrivateKey.from_private_bytes(bytes([1]) * 32)),
        )
    ]
    keyring["reviewers"] = {
        reviewer_id: b64encode(key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )).decode("ascii")
        for reviewer_id, key in (
            ("reviewer-a", Ed25519PrivateKey.from_private_bytes(bytes(32))),
            ("reviewer-b", Ed25519PrivateKey.from_private_bytes(bytes([1]) * 32)),
        )
    }

    with pytest.raises(ValueError, match="not approved by signing reviewer"):
        create_publication(snapshot, rule_set, approvals, keyring)


def test_signed_publication_api_matches_core_workflow(signed_policy_case):
    snapshot, rule_set, keyring, approvals = signed_policy_case
    client = TestClient(app)

    prepared = client.post("/v1/approval-message", json={"snapshot": snapshot, "rules": rule_set})
    assert prepared.status_code == 200
    assert prepared.json() == prepare_approval(snapshot, rule_set)

    published = client.post("/v1/policy-publication", json={
        "snapshot": snapshot, "rules": rule_set, "approvals": approvals, "keyring": keyring,
    })
    assert published.status_code == 200
    publication = published.json()
    verified = client.post("/v1/policy-publication/verify", json={
        "publication": publication, "keyring": keyring,
    })

    assert verified.status_code == 200
    assert verified.json()["valid"] is True
    assert client.post("/v1/policy-publication", json={
        "snapshot": snapshot, "rules": rule_set, "approvals": {}, "keyring": keyring,
    }).status_code == 422
