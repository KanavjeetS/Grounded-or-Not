from base64 import b64decode, b64encode
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
import rfc8785
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app
import grounded.cli as cli_module
from grounded.cli import app as cli_app
from grounded.policy import compile_text_policies
from grounded.policy_signing import approval_message, canonical_bundle_bytes, create_publication, prepare_approval, verify_publication
from grounded.merkle import create_inclusion_proof, merkle_root, verify_inclusion_proof
from grounded.policy_store import (
    activate_publication, export_policy_store, install_publication, inspect_policy_store,
    resolve_publication_at, restore_policy_store, verify_policy_store_backup,
)
from grounded.active_policy import _resolved_required_mentions, replay_resolved_publication, verify_active_publication
from grounded.impact_store import load_impact_reviews
from grounded.claim_binding import validate_claim_binding_references
from grounded.contracts import ActiveGuardrailResponse
from grounded.guardrail import decide_delivery
from grounded.published_claim_diagnostic import diagnose_published_claim_at, diagnose_published_phrase_at
from grounded.replay import report_hash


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
        "merkle_root": prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    return snapshot, rule_set, keyring, approvals, private_keys


def test_signed_publication_verifies_against_trusted_reviewer_keys(signed_policy_case):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)

    verified = verify_publication(artifact, keyring)

    assert verified["valid"] is True
    assert verified["bundle_hash"] == artifact["bundle_hash"]
    assert verified["merkle_root"] == artifact["merkle_root"]
    assert verified["reviewers"] == ["reviewer-a", "reviewer-b"]
    assert artifact["schema_version"] == "1.2"


def test_legacy_v11_binding_publication_keeps_its_original_merkle_root(signed_policy_case):
    snapshot, rules, keyring, _, private_keys = signed_policy_case
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    legacy_binding = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    rules["claim_bindings"] = [{
        "binding_id": "refunds/legacy-phrase-v1", "phrase": "Refunds are offered within 30 days.",
        "claim": legacy_binding["claim"], "registry": legacy_binding["registry"],
        "review": {"status": "approved", "by": ["reviewer-a", "reviewer-b"]},
    }]
    bundle_hash = "sha256:" + sha256(canonical_bundle_bytes(snapshot, rules)).hexdigest()
    old_root = merkle_root(snapshot, rules, include_claim_bindings=False)
    message = approval_message(bundle_hash, old_root)
    artifact = {
        "schema_version": "1.1", "status": "published", "bundle_hash": bundle_hash, "merkle_root": old_root,
        "snapshot": snapshot, "rules": rules, "as_of": None,
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    artifact["publication_hash"] = "sha256:" + sha256(rfc8785.dumps(artifact)).hexdigest()

    verified = verify_publication(artifact, keyring)

    assert verified["valid"] is True
    assert verified["merkle_root"] == old_root
    api = TestClient(app)
    legacy_clause_proof = api.post("/v1/policy-publication/proof", json={
        "publication": artifact, "keyring": keyring, "kind": "clause",
        "item_id": snapshot["clauses"][0]["clause_id"],
    })
    assert legacy_clause_proof.status_code == 200
    assert legacy_clause_proof.json()["merkle_root"] == old_root
    assert verify_inclusion_proof(legacy_clause_proof.json()["proof"], old_root) is True
    unsupported_binding_proof = api.post("/v1/policy-publication/proof", json={
        "publication": artifact, "keyring": keyring, "kind": "claim_binding",
        "item_id": "refunds/legacy-phrase-v1",
    })
    assert unsupported_binding_proof.status_code == 422
    clause_proof = create_inclusion_proof(
        snapshot, rules, "clause", snapshot["clauses"][0]["clause_id"], include_claim_bindings=False,
    )
    assert verify_inclusion_proof(clause_proof, old_root) is True
    with pytest.raises(ValueError, match="No claim_binding"):
        create_inclusion_proof(snapshot, rules, "claim_binding", "refunds/legacy-phrase-v1", include_claim_bindings=False)


def test_signed_exact_phrase_binding_stays_candidate_only(signed_policy_case, tmp_path, monkeypatch):
    snapshot, rules, keyring, _, private_keys = signed_policy_case
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    legacy = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    reviewers = ["reviewer-a", "reviewer-b"]
    rules["claim_bindings"] = [{
        "binding_id": "refunds/return-window-30-days-v1",
        "phrase": (base / "answer-30-days.txt").read_text(encoding="utf-8"),
        "claim": legacy["claim"], "registry": legacy["registry"],
        "review": {"status": "approved", "by": reviewers},
    }]
    prepared = prepare_approval(snapshot, rules)
    message = b64decode(prepared["message_base64"], validate=True)
    approvals = {
        "schema_version": "0.1", "bundle_hash": prepared["bundle_hash"],
        "merkle_root": prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(private_keys[reviewer_id].sign(message)).decode("ascii")}
            for reviewer_id in reviewers
        ],
    }
    publication = create_publication(snapshot, rules, approvals, keyring)
    binding_id = rules["claim_bindings"][0]["binding_id"]
    api = TestClient(app)
    proof_response = api.post("/v1/policy-publication/proof", json={
        "publication": publication, "keyring": keyring, "kind": "claim_binding", "item_id": binding_id,
    })
    assert proof_response.status_code == 200
    proof = proof_response.json()
    assert proof["proof"]["leaf"]["value"]["phrase"] == rules["claim_bindings"][0]["phrase"]
    verification_response = api.post("/v1/policy-publication/proof/verify", json={
        "publication": publication, "keyring": keyring, "proof": proof["proof"],
    })
    assert verification_response.status_code == 200 and verification_response.json()["valid"] is True

    publication_file, keyring_file = tmp_path / "publication.json", tmp_path / "keyring.json"
    publication_file.write_text(json.dumps(publication), encoding="utf-8")
    keyring_file.write_text(json.dumps(keyring), encoding="utf-8")
    cli_proof = CliRunner().invoke(cli_app, [
        "prove-publication", str(publication_file), "--keyring", str(keyring_file),
        "--kind", "claim_binding", "--item-id", binding_id,
    ])
    assert cli_proof.exit_code == 0, cli_proof.output
    cli_proof_document = json.loads(cli_proof.output)
    assert cli_proof_document["proof"]["kind"] == "claim_binding"
    proof_file = tmp_path / "binding-proof.json"
    proof_file.write_text(cli_proof.output, encoding="utf-8")
    cli_verified = CliRunner().invoke(cli_app, [
        "verify-proof", str(publication_file), str(proof_file), "--keyring", str(keyring_file),
    ])
    assert cli_verified.exit_code == 0 and json.loads(cli_verified.output)["valid"] is True

    store = tmp_path / "policy-store"
    install_publication(store, publication, keyring)
    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(store))
    answer = (base / "answer-30-days.txt").read_text(encoding="utf-8")
    context = json.loads((base / "clearance-context.json").read_text(encoding="utf-8"))

    active_result = verify_active_publication(
        store, keyring, answer, customer_context=context, resolved_at="2099-12-31T23:59:59Z",
    )
    assert active_result["policy_coverage"]["policy_coverage_verified"] is False
    assert active_result["report"]["answer_verdict"] == "NEEDS_REVIEW"
    assert active_result["policy_diagnostics"][0]["diagnostic_status"] == "VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE"

    result = diagnose_published_phrase_at(
        store, "2099-12-31T23:59:59Z", keyring, answer, context,
    )

    assert result["diagnostic_status"] == "VERIFIED_SIGNED_EXACT_PHRASE_CANDIDATE"
    assert result["answer_verdict"] == "NEEDS_REVIEW"
    assert result["natural_language_mapping_verified"] is True
    assert result["registry_review_verified"] is True
    assert result["policy_coverage_verified"] is False
    assert result["claim_diagnostic"]["diagnostic_verdict"] == "CONTRADICTED"
    assert result["binding"]["binding_id"] == "refunds/return-window-30-days-v1"

    response = TestClient(app).post("/v1/policy-store/phrase-diagnostic", json={
        "timestamp": "2099-12-31T23:59:59Z", "keyring": keyring, "answer": answer, "customer_context": context,
    })
    assert response.status_code == 200 and response.json() == result

    answer_file, keyring_file, context_file = (tmp_path / name for name in ("answer.txt", "keyring.json", "context.json"))
    answer_file.write_text(answer, encoding="utf-8")
    keyring_file.write_text(json.dumps(keyring), encoding="utf-8")
    context_file.write_text(json.dumps(context), encoding="utf-8")
    cli_result = CliRunner().invoke(cli_app, [
        "diagnose-published-phrase", "--answer", str(answer_file), "--keyring", str(keyring_file),
        "--context", str(context_file), "--store", str(store), "--at", "2099-12-31T23:59:59Z",
    ])
    assert cli_result.exit_code == 0 and json.loads(cli_result.stdout) == result

    unbound = diagnose_published_phrase_at(
        store, "2099-12-31T23:59:59Z", keyring, "Refunds are always available.", {},
    )
    assert unbound["diagnostic_status"] == "UNBOUND_EXACT_PHRASE"
    assert unbound["answer_verdict"] == "NEEDS_REVIEW"
    assert unbound["natural_language_mapping_verified"] is False

    multi_claim = diagnose_published_phrase_at(
        store, "2099-12-31T23:59:59Z", keyring, "Refunds are available. Shipping is free.", {},
    )
    assert multi_claim["diagnostic_status"] == "UNBOUND_EXACT_PHRASE"
    assert multi_claim["answer_verdict"] == "NEEDS_REVIEW"


def test_complete_signed_policy_coverage_applies_replayable_answer_verdict(signed_policy_case, tmp_path):
    snapshot, rules, keyring, _, private_keys = signed_policy_case
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    binding = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    reviewers = ["reviewer-a", "reviewer-b"]
    rules["claim_bindings"] = [{
        "binding_id": "refunds/return-window-30-days-v1",
        "phrase": (base / "answer-30-days.txt").read_text(encoding="utf-8"),
        "claim": binding["claim"], "registry": binding["registry"],
        "review": {"status": "approved", "by": reviewers},
    }]
    rules["source_coverage_reviews"] = []
    for clause in snapshot["clauses"]:
        cited_rule_ids = [rule["rule_id"] for rule in rules["rules"]
                          if any(source["clause"] == clause["clause_id"] for source in rule["source"])]
        rules["source_coverage_reviews"].append({
            "clause_id": clause["clause_id"], "disposition": "GOVERNING",
            "rule_ids": cited_rule_ids, "rationale": "",
            "review": {"status": "approved", "by": reviewers},
        })
    prepared = prepare_approval(snapshot, rules, require_source_coverage_review=True)
    message = b64decode(prepared["message_base64"], validate=True)
    approvals = {
        "schema_version": "0.1", "bundle_hash": prepared["bundle_hash"],
        "merkle_root": prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    publication = create_publication(
        snapshot, rules, approvals, keyring, require_source_coverage_review=True,
    )
    store = tmp_path / "complete-policy-store"
    install_publication(store, publication, keyring)
    answer = (base / "answer-30-days.txt").read_text(encoding="utf-8")
    context = json.loads((base / "clearance-context.json").read_text(encoding="utf-8"))
    timestamp = "2099-12-31T23:59:59Z"

    result = verify_active_publication(
        store, keyring, answer, customer_context=context, resolved_at=timestamp,
    )

    assert result["policy_coverage"]["policy_coverage_verified"] is True
    assert result["policy_coverage"]["source_review"]["complete"] is True
    assert result["policy_diagnostics"][0]["diagnostic_status"] == "VERIFIED_SIGNED_EXACT_PHRASE_POLICY"
    assert result["policy_diagnostics"][0]["policy_coverage_verified"] is True
    assert result["report"]["answer_verdict"] == "POLICY_VIOLATION"
    claim = result["report"]["claims"][0]
    assert claim["verdict"] == "CONTRADICTED"
    assert any(item["clause"] == snapshot["clauses"][1]["clause_id"] for item in claim["evidence"])
    assert isinstance(claim["rule_trace"]["counterexample"]["facts"], dict)
    assert result["report"]["provenance"]["report_hash"] == report_hash(result["report"])
    wire_response = ActiveGuardrailResponse.model_validate({
        "schema_version": "0.1", "tenant_id": "synthetic-tenant",
        "resolved_at": result["resolved_at"], "publication_hash": result["publication_hash"],
        "snapshot_id": result["snapshot_id"], "report": result["report"],
        "delivery": decide_delivery(result["report"]),
        "policy_diagnostics": result["policy_diagnostics"],
        "policy_diagnostics_truncated": result["policy_diagnostics_truncated"],
        "policy_coverage": result["policy_coverage"],
    }).model_dump(mode="json", exclude_unset=True)
    assert "sample" not in wire_response["report"]

    resolved = resolve_publication_at(store, timestamp, keyring)
    replayed = replay_resolved_publication(
        wire_response["report"], resolved, answer, customer_context=context,
    )
    assert replayed["matched"] is True

    answer_path = tmp_path / "answer.txt"
    keyring_path = tmp_path / "keyring.json"
    context_path = tmp_path / "context.json"
    impact_store_path = tmp_path / "impact-reviews.sqlite3"
    answer_path.write_text(answer, encoding="utf-8")
    keyring_path.write_text(json.dumps(keyring), encoding="utf-8")
    context_path.write_text(json.dumps(context), encoding="utf-8")
    cli_result = CliRunner().invoke(cli_app, [
        "check", "--answer", str(answer_path), "--active-policy-store", str(store),
        "--keyring", str(keyring_path), "--context", str(context_path), "--resolved-at", timestamp,
        "--impact-review-store", str(impact_store_path),
    ])
    assert cli_result.exit_code == 30, cli_result.output
    cli_report = json.loads(cli_result.stdout)["report"]
    assert cli_report["answer_verdict"] == result["report"]["answer_verdict"]
    assert cli_report["provenance"]["report_hash"] == result["report"]["provenance"]["report_hash"]
    stored_reviews = load_impact_reviews(impact_store_path, snapshot["snapshot_id"])
    assert stored_reviews == [result["impact_review"]]


def test_signed_required_facts_are_reported_with_their_source(signed_policy_case, tmp_path):
    _, rules, keyring, _, private_keys = signed_policy_case
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    source_dir = tmp_path / "policies"
    source_dir.mkdir()
    obligation_text = "A return request requires the order number and a photo of the item."
    original = (base / "policies/refunds.txt").read_bytes().rstrip(b"\r\n")
    (source_dir / "refunds.txt").write_bytes(
        original + b"\r\n\r\n" + obligation_text.encode("utf-8") + b"\r\n",
    )
    snapshot = compile_text_policies(source_dir)
    obligation_clause = snapshot["clauses"][2]
    reviewers = ["reviewer-a", "reviewer-b"]
    rules["rules"].append({
        "rule_id": "refunds/R-4.4", "kind": "OBLIGATION", "subject": "customer",
        "action": "submit_return_request", "object": "return_request", "applies_to": {},
        "conditions": [], "exceptions": [], "overridden_by": [], "materiality": "procedure",
        "source": [{"clause": obligation_clause["clause_id"], "chars": obligation_clause["chars"]}],
        "review": {"status": "approved", "by": reviewers},
    })
    binding = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    registry = binding["registry"] | {"must_mention": [
        {"id": "refunds/return-request-details", "rule_id": "refunds/R-4.4",
         "fact": "Include the order number and a photo of the item.",
         "phrases": ["order number", "order ID", "photo of the item"]},
    ]}
    rules["claim_bindings"] = [{
        "binding_id": "refunds/return-window-30-days-v1",
        "phrase": (base / "answer-30-days.txt").read_text(encoding="utf-8"),
        "claim": binding["claim"], "registry": registry,
        "review": {"status": "approved", "by": reviewers},
    }]
    rules["source_coverage_reviews"] = []
    for clause in snapshot["clauses"]:
        cited_rule_ids = [rule["rule_id"] for rule in rules["rules"]
                          if any(source["clause"] == clause["clause_id"] for source in rule["source"])]
        rules["source_coverage_reviews"].append({
            "clause_id": clause["clause_id"], "disposition": "GOVERNING",
            "rule_ids": cited_rule_ids, "rationale": "Reviewed source clause.",
            "review": {"status": "approved", "by": reviewers},
        })
    prepared = prepare_approval(snapshot, rules, require_source_coverage_review=True)
    message = b64decode(prepared["message_base64"], validate=True)
    approvals = {
        "schema_version": "0.1", "bundle_hash": prepared["bundle_hash"],
        "merkle_root": prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    publication = create_publication(
        snapshot, rules, approvals, keyring, require_source_coverage_review=True,
    )
    store = tmp_path / "required-facts-policy-store"
    install_publication(store, publication, keyring)

    answer = (base / "answer-30-days.txt").read_text(encoding="utf-8")
    context = json.loads((base / "clearance-context.json").read_text(encoding="utf-8"))
    result = verify_active_publication(
        store, keyring, answer, customer_context=context, resolved_at="2099-12-31T23:59:59Z",
    )

    assert result["policy_coverage"]["policy_coverage_verified"] is True
    assert result["policy_coverage"]["required_facts_registry_verified"] is True
    assert result["policy_coverage"]["active_required_fact_count"] == 1
    assert result["report"]["missing_required_facts"] == [{
        "fact": "Include the order number and a photo of the item.",
        "clause": obligation_clause["clause_id"], "materiality": "procedure",
    }]
    assert result["report"]["answer_verdict"] == "POLICY_VIOLATION"
    assert result["report"]["provenance"]["report_hash"] == report_hash(result["report"])

    answer_path = tmp_path / "required-facts-answer.txt"
    keyring_path = tmp_path / "required-facts-keyring.json"
    context_path = tmp_path / "required-facts-context.json"
    answer_path.write_text(answer, encoding="utf-8")
    keyring_path.write_text(json.dumps(keyring), encoding="utf-8")
    context_path.write_text(json.dumps(context), encoding="utf-8")
    cli_result = CliRunner().invoke(cli_app, [
        "check", "--answer", str(answer_path), "--active-policy-store", str(store),
        "--keyring", str(keyring_path), "--context", str(context_path),
        "--resolved-at", "2099-12-31T23:59:59Z",
    ])
    assert cli_result.exit_code == 30, cli_result.output
    cli_report = json.loads(cli_result.stdout)["report"]
    assert cli_report["missing_required_facts"] == result["report"]["missing_required_facts"]
    assert cli_report["provenance"]["report_hash"] == result["report"]["provenance"]["report_hash"]


def test_claim_binding_requires_same_scope_unconditional_obligations(signed_policy_case):
    snapshot, rules, _, _, _ = signed_policy_case
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    binding = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    rules["claim_bindings"] = [{
        "binding_id": "refunds/return-window-30-days-v1",
        "phrase": (base / "answer-30-days.txt").read_text(encoding="utf-8"),
        "claim": binding["claim"], "registry": binding["registry"],
        "review": {"status": "approved", "by": ["reviewer-a", "reviewer-b"]},
    }]
    rules["rules"].append({
        "rule_id": "refunds/R-4.4", "kind": "OBLIGATION", "subject": "customer",
        "action": "receive_refund", "object": "item", "applies_to": {}, "conditions": [],
        "exceptions": [], "overridden_by": [], "materiality": "procedure",
        "source": [{"clause": snapshot["clauses"][0]["clause_id"], "chars": snapshot["clauses"][0]["chars"]}],
        "review": {"status": "approved", "by": ["reviewer-a", "reviewer-b"]},
    })

    errors = validate_claim_binding_references(rules)

    assert any("unconditional obligation 'refunds/R-4.4'" in error and "must be registered" in error
               for error in errors)


def test_legacy_or_conditional_required_obligations_keep_registry_unverified():
    reviewers = ["reviewer-a", "reviewer-b"]
    rule = {
        "rule_id": "refunds/R-4.4", "kind": "OBLIGATION", "subject": "customer",
        "action": "receive_refund", "object": "item", "conditions": [], "applies_to": {},
        "exceptions": [], "overridden_by": [], "source": [{"clause": "clause-1", "chars": [0, 10]}],
        "materiality": "procedure", "review": {"status": "approved", "by": reviewers},
    }
    binding = {
        "binding_id": "binding-1", "claim": {"subject": "customer", "action": "receive_refund", "object": "item"},
        "registry": {"conditions": [], "exception_ids": []},
    }
    resolved = {
        "resolved_at": "2099-12-31T23:59:59Z",
        "publication": {
            "snapshot": {
                "clauses": [{"clause_id": "clause-1", "document_id": "refunds.txt"}],
                "documents": [{"document_id": "refunds.txt"}],
            },
            "rules": {
                "rules": [rule], "claim_bindings": [binding],
                "source_coverage_reviews": [{
                    "clause_id": "clause-1", "disposition": "GOVERNING", "rule_ids": [rule["rule_id"]],
                    "review": {"status": "approved", "by": reviewers},
                }],
            },
            "approvals": [{"reviewer_id": reviewer} for reviewer in reviewers],
        },
    }
    diagnostics = [{"binding": {"binding_id": binding["binding_id"]}}]

    assert _resolved_required_mentions(resolved, diagnostics) == ([], False)

    binding["registry"]["must_mention"] = [{
        "id": "return-details", "rule_id": rule["rule_id"], "fact": "Return details",
        "phrases": ["return details"],
    }]
    assert _resolved_required_mentions(resolved, diagnostics)[1] is True

    rule["conditions"] = [{"var": "days_since_delivery", "op": "<=", "value": 14}]
    assert _resolved_required_mentions(resolved, diagnostics) == ([], False)


def test_phrase_binding_requires_every_publication_signer(signed_policy_case):
    snapshot, rules, keyring, _, private_keys = signed_policy_case
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    legacy = json.loads((base / "answer-30-bindings.json").read_text(encoding="utf-8"))[0]
    rules["claim_bindings"] = [{
        "binding_id": "refunds/return-window-30-days-v1",
        "phrase": (base / "answer-30-days.txt").read_text(encoding="utf-8"),
        "claim": legacy["claim"], "registry": legacy["registry"],
        "review": {"status": "approved", "by": ["reviewer-a", "reviewer-c"]},
    }]
    prepared = prepare_approval(snapshot, rules)
    message = b64decode(prepared["message_base64"], validate=True)
    updated_approvals = {
        "schema_version": "0.1", "bundle_hash": prepared["bundle_hash"],
        "merkle_root": prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(private_keys[reviewer_id].sign(message)).decode("ascii")}
            for reviewer_id in ("reviewer-a", "reviewer-b")
        ],
    }
    with pytest.raises(ValueError, match="not approved by signing reviewer.*reviewer-b"):
        create_publication(snapshot, rules, updated_approvals, keyring)


def test_legacy_v1_publication_remains_verifiable(signed_policy_case, tmp_path):
    snapshot, rule_set, keyring, _, private_keys = signed_policy_case
    bundle_hash = "sha256:" + sha256(canonical_bundle_bytes(snapshot, rule_set)).hexdigest()
    message = approval_message(bundle_hash)
    artifact = {
        "schema_version": "1.0", "status": "published", "bundle_hash": bundle_hash,
        "snapshot": snapshot, "rules": rule_set, "as_of": None,
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    artifact["publication_hash"] = "sha256:" + sha256(rfc8785.dumps(artifact)).hexdigest()

    verified = verify_publication(artifact, keyring)

    assert verified["valid"] is True
    assert verified["bundle_hash"] == bundle_hash
    assert verified["merkle_root"] is None
    assert verified["reviewers"] == ["reviewer-a", "reviewer-b"]

    artifact_path = tmp_path / "legacy-publication.json"
    keyring_path = tmp_path / "keyring.json"
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    keyring_path.write_text(json.dumps(keyring), encoding="utf-8")
    runner = CliRunner()
    cli_result = runner.invoke(cli_app, ["verify-publication", str(artifact_path), "--keyring", str(keyring_path)])
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.output)["merkle_root"] is None
    proof_result = runner.invoke(cli_app, [
        "prove-publication", str(artifact_path), "--keyring", str(keyring_path), "--kind", "clause",
        "--item-id", snapshot["clauses"][0]["clause_id"],
    ])
    assert proof_result.exit_code == 2
    assert "do not contain an authenticated Merkle root" in proof_result.output


def test_publication_rejects_content_tampering(signed_policy_case):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)
    tampered = deepcopy(artifact)
    tampered["rules"]["rules"][0]["conditions"][0]["value"] += 1

    with pytest.raises(ValueError, match="publication hash|bundle hash|integrity"):
        verify_publication(tampered, keyring)


def test_publication_rejects_invalid_or_duplicate_signatures(signed_policy_case):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    invalid = deepcopy(approvals)
    invalid["approvals"][0]["signature"] = b64encode(bytes(64)).decode("ascii")
    with pytest.raises(ValueError, match="Invalid Ed25519 approval"):
        create_publication(snapshot, rule_set, invalid, keyring)

    duplicate = deepcopy(approvals)
    duplicate["approvals"][1]["reviewer_id"] = duplicate["approvals"][0]["reviewer_id"]
    with pytest.raises(ValueError, match="Duplicate approval"):
        create_publication(snapshot, rule_set, duplicate, keyring)


def test_publication_requires_signing_reviewers_on_every_rule(signed_policy_case):
    snapshot, rule_set, keyring, approvals, private_keys = signed_policy_case
    rule_set["rules"][0]["review"]["by"] = ["reviewer-a", "reviewer-c"]
    prepared = prepare_approval(snapshot, rule_set)
    approvals["bundle_hash"] = prepared["bundle_hash"]
    approvals["merkle_root"] = prepared["merkle_root"]
    message = b64decode(prepared["message_base64"], validate=True)
    approvals["approvals"] = [
        {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
        for reviewer_id, key in (
            ("reviewer-a", private_keys["reviewer-a"]),
            ("reviewer-b", private_keys["reviewer-b"]),
        )
    ]
    keyring["reviewers"] = {
        reviewer_id: b64encode(key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )).decode("ascii")
        for reviewer_id, key in (
            ("reviewer-a", private_keys["reviewer-a"]),
            ("reviewer-b", private_keys["reviewer-b"]),
        )
    }

    with pytest.raises(ValueError, match="not approved by signing reviewer"):
        create_publication(snapshot, rule_set, approvals, keyring)


def test_signed_publication_api_matches_core_workflow(signed_policy_case):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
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

    clause_id = snapshot["clauses"][0]["clause_id"]
    proof_response = client.post("/v1/policy-publication/proof", json={
        "publication": publication, "keyring": keyring, "kind": "clause", "item_id": clause_id,
    })
    assert proof_response.status_code == 200
    proof = proof_response.json()
    check_response = client.post("/v1/policy-publication/proof/verify", json={
        "publication": publication, "keyring": keyring, "proof": proof["proof"],
    })
    assert check_response.status_code == 200
    assert check_response.json()["valid"] is True


def test_merkle_proof_binds_complete_clause_and_rule_records(signed_policy_case):
    snapshot, rule_set, _, _, _ = signed_policy_case
    entries = [("clause", clause["clause_id"]) for clause in snapshot["clauses"]]
    entries.extend(("rule", rule["rule_id"]) for rule in rule_set["rules"])
    for kind, item_id in entries:
        proof = create_inclusion_proof(snapshot, rule_set, kind, item_id)
        assert verify_inclusion_proof(proof, proof["merkle_root"]) is True
        changed = deepcopy(proof)
        changed["leaf"]["value"]["text" if kind == "clause" else "subject"] += " tampered"
        assert verify_inclusion_proof(changed, proof["merkle_root"]) is False


def test_merkle_proof_binds_complete_claim_binding_record(signed_policy_case):
    snapshot, rule_set, _, _, _ = signed_policy_case
    binding = {
        "binding_id": "refund-phrase-v1", "phrase": "Refunds are available within 30 days.",
        "claim": {"subject": "customer", "action": "receive_refund"},
        "registry": {"conditions": [], "exception_ids": []},
        "review": {"status": "approved", "by": ["reviewer-a", "reviewer-b"]},
    }
    rule_set["claim_bindings"] = [binding]
    proof = create_inclusion_proof(snapshot, rule_set, "claim_binding", binding["binding_id"])

    assert verify_inclusion_proof(proof, proof["merkle_root"]) is True
    changed = deepcopy(proof)
    changed["leaf"]["value"]["phrase"] += " definitely"
    assert verify_inclusion_proof(changed, proof["merkle_root"]) is False
    mismatched_identity = deepcopy(proof)
    mismatched_identity["leaf"]["value"]["binding_id"] = "another-binding"
    with pytest.raises(ValueError, match="declared identifier"):
        verify_inclusion_proof(mismatched_identity, proof["merkle_root"])


def test_merkle_proof_rejects_wrong_root_and_path(signed_policy_case):
    snapshot, rule_set, _, _, _ = signed_policy_case
    last_rule_id = sorted(rule_set["rules"], key=lambda rule: rule["rule_id"])[-1]["rule_id"]
    proof = create_inclusion_proof(snapshot, rule_set, "rule", last_rule_id)
    with pytest.raises(ValueError, match="different root"):
        verify_inclusion_proof(proof, "sha256:" + "0" * 64)
    changed_path = deepcopy(proof)
    changed_path["siblings"][0]["side"] = "left" if changed_path["siblings"][0]["side"] == "right" else "right"
    with pytest.raises(ValueError, match="direction"):
        verify_inclusion_proof(changed_path, proof["merkle_root"])



def test_merkle_duplicate_last_leaf_is_required_for_odd_tree():
    snapshot = {"clauses": [{"clause_id": f"c{i}", "text": f"text {i}"} for i in range(3)]}
    rule_set = {"rules": []}
    proof = create_inclusion_proof(snapshot, rule_set, "clause", "c2")
    assert proof["leaf_count"] == 3
    assert verify_inclusion_proof(proof, proof["merkle_root"]) is True

    changed = deepcopy(proof)
    changed["siblings"][0]["hash"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="repeat its own hash"):
        verify_inclusion_proof(changed, proof["merkle_root"])


def test_cli_proves_and_verifies_signed_policy_inclusion(signed_policy_case, tmp_path):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    publication = create_publication(snapshot, rule_set, approvals, keyring)
    publication_path = tmp_path / "publication.json"
    keyring_path = tmp_path / "keyring.json"
    publication_path.write_text(json.dumps(publication), encoding="utf-8")
    keyring_path.write_text(json.dumps(keyring), encoding="utf-8")
    item_id = snapshot["clauses"][0]["clause_id"]

    runner = CliRunner()
    proof_result = runner.invoke(cli_app, [
        "prove-publication", str(publication_path), "--keyring", str(keyring_path),
        "--kind", "clause", "--item-id", item_id,
    ])
    assert proof_result.exit_code == 0, proof_result.output
    proof_path = tmp_path / "proof.json"
    proof_path.write_text(proof_result.output, encoding="utf-8")

    verified = runner.invoke(cli_app, [
        "verify-proof", str(publication_path), str(proof_path), "--keyring", str(keyring_path),
    ])
    assert verified.exit_code == 0, verified.output
    assert json.loads(verified.output)["valid"] is True

    tampered = json.loads(proof_result.output)
    tampered["proof"]["leaf"]["value"]["text"] += " tampered"
    tampered_path = tmp_path / "tampered-proof.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    rejected = runner.invoke(cli_app, [
        "verify-proof", str(publication_path), str(tampered_path), "--keyring", str(keyring_path),
    ])
    assert rejected.exit_code == 2
    assert json.loads(rejected.output)["valid"] is False


def test_local_policy_store_installs_verifies_and_rolls_back(signed_policy_case, tmp_path):
    snapshot, rule_set, keyring, approvals, private_keys = signed_policy_case
    first = create_publication(snapshot, rule_set, approvals, keyring)
    as_of = "2026-12-10"
    prepared = prepare_approval(snapshot, rule_set, as_of)
    message = b64decode(prepared["message_base64"], validate=True)
    next_approvals = {
        "schema_version": "0.1", "bundle_hash": prepared["bundle_hash"], "merkle_root": prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    second = create_publication(snapshot, rule_set, next_approvals, keyring, as_of)
    store = tmp_path / "policy-store"

    first_install = install_publication(store, first, keyring)
    second_install = install_publication(store, second, keyring)
    assert first_install["action"] == "publish"
    assert second_install["current_publication_hash"] == second["publication_hash"]
    assert second_install["event_count"] == 2

    third_as_of = "2026-12-11"
    third_prepared = prepare_approval(snapshot, rule_set, third_as_of)
    third_message = b64decode(third_prepared["message_base64"], validate=True)
    third_approvals = {
        "schema_version": "0.1", "bundle_hash": third_prepared["bundle_hash"], "merkle_root": third_prepared["merkle_root"],
        "approvals": [
            {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(third_message)).decode("ascii")}
            for reviewer_id, key in private_keys.items()
        ],
    }
    third = create_publication(snapshot, rule_set, third_approvals, keyring, third_as_of)
    third_install = install_publication(store, third, keyring)
    assert third_install["event_count"] == 3

    rollback = activate_publication(store, first["publication_hash"], keyring)
    assert rollback["action"] == "activate"
    verified = inspect_policy_store(store, keyring)
    assert verified["valid"] is True
    assert verified["event_count"] == 4
    assert verified["publication_count"] == 3
    assert verified["current_publication_hash"] == first["publication_hash"]
    hot = store / "hot"
    assert json.loads((hot / "current.json").read_text(encoding="utf-8"))["publication_hash"] == first["publication_hash"]
    assert json.loads((hot / "previous-1.json").read_text(encoding="utf-8"))["publication_hash"] == third["publication_hash"]
    assert json.loads((hot / "previous-2.json").read_text(encoding="utf-8"))["publication_hash"] == second["publication_hash"]
    assert resolve_publication_at(store, verified["events"][1]["recorded_at"], keyring)["publication"]["publication_hash"] == second["publication_hash"]
    assert resolve_publication_at(store, verified["events"][2]["recorded_at"], keyring)["publication"]["publication_hash"] == third["publication_hash"]
    assert resolve_publication_at(store, verified["events"][3]["recorded_at"], keyring)["publication"]["publication_hash"] == first["publication_hash"]
    with pytest.raises(ValueError, match="No policy publication was active"):
        resolve_publication_at(store, "2000-01-01T00:00:00Z", keyring)
    unchanged = install_publication(store, first, keyring)
    assert unchanged["action"] == "unchanged"
    assert unchanged["event_count"] == 4

    (hot / "current.json").write_text("partial", encoding="utf-8")
    repaired = inspect_policy_store(store, keyring)
    assert repaired["hot_cache_refreshed"] is True
    assert json.loads((hot / "current.json").read_text(encoding="utf-8"))["publication_hash"] == first["publication_hash"]

    event_path = sorted((store / "events").glob("event_*.json"))[-1]
    tampered_event = json.loads(event_path.read_text(encoding="utf-8"))
    tampered_event["action"] = "publish"
    event_path.write_text(json.dumps(tampered_event), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity check failed"):
        inspect_policy_store(store, keyring)


def test_policy_store_backup_restores_verified_history_and_cli_round_trips(signed_policy_case, tmp_path):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    publication = create_publication(snapshot, rule_set, approvals, keyring)
    source_store = tmp_path / "source-store"
    install_publication(source_store, publication, keyring)
    backup = export_policy_store(source_store, keyring)
    restored_store = tmp_path / "restored-store"

    verification = verify_policy_store_backup(backup, keyring)

    assert verification == {
        "schema_version": "0.1", "valid": True, "backup_hash": backup["backup_hash"],
        "event_count": 1, "publication_count": 1,
    }

    result = restore_policy_store(restored_store, backup, keyring)

    assert result["restored"] is True
    assert result["backup_hash"] == backup["backup_hash"]
    source_state = inspect_policy_store(source_store, keyring)
    restored_state = inspect_policy_store(restored_store, keyring)
    assert restored_state["events"] == source_state["events"]
    assert restored_state["current_publication_hash"] == publication["publication_hash"]
    assert (restored_store / "hot" / "current.json").is_file()

    backup_path, keyring_path = tmp_path / "policy-store-backup.json", tmp_path / "keyring.json"
    backup_path.write_text(json.dumps(backup), encoding="utf-8")
    keyring_path.write_text(json.dumps(keyring), encoding="utf-8")
    cli_backup = CliRunner().invoke(cli_app, [
        "backup-policy-store", "--keyring", str(keyring_path), "--store", str(source_store),
        "--out", str(tmp_path / "cli-backup.json"),
    ])
    assert cli_backup.exit_code == 0, cli_backup.output
    cli_verify = CliRunner().invoke(cli_app, [
        "verify-policy-store-backup", str(backup_path), "--keyring", str(keyring_path),
    ])
    assert cli_verify.exit_code == 0, cli_verify.output
    assert json.loads(cli_verify.stdout)["valid"] is True
    cli_restore_store = tmp_path / "cli-restored-store"
    cli_restore = CliRunner().invoke(cli_app, [
        "restore-policy-store", str(backup_path), "--keyring", str(keyring_path),
        "--store", str(cli_restore_store),
    ])
    assert cli_restore.exit_code == 0, cli_restore.output
    assert inspect_policy_store(cli_restore_store, keyring)["events"] == source_state["events"]

    tampered = deepcopy(backup)
    tampered["events"][0]["action"] = "activate"
    rejected_store = tmp_path / "rejected-restore"
    with pytest.raises(ValueError, match="content hash"):
        restore_policy_store(rejected_store, tampered, keyring)
    assert not rejected_store.exists()
    with pytest.raises(FileExistsError, match="already exists"):
        restore_policy_store(source_store, backup, keyring)


def test_policy_store_backup_api_returns_verified_bundle(signed_policy_case, tmp_path, monkeypatch):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    publication = create_publication(snapshot, rule_set, approvals, keyring)
    store = tmp_path / "api-backup-store"
    recovery = tmp_path / "api-recovery-store"
    install_publication(store, publication, keyring)
    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(store))
    monkeypatch.setenv("GROUNDED_POLICY_STORE_RESTORE_DIR", str(recovery))

    identity = TestClient(app).get("/v1/auth/identity")
    assert identity.status_code == 200
    assert isinstance(identity.json()["idempotency_enabled"], bool)

    response = TestClient(app).post("/v1/policy-store/backup", json={"keyring": keyring})

    assert response.status_code == 200
    backup = response.json()
    assert backup["events"][0]["publication_hash"] == publication["publication_hash"]
    restored = restore_policy_store(tmp_path / "api-backup-restored", backup, keyring)
    assert restored["restored"] is True

    response = TestClient(app).post("/v1/policy-store/restore", json={"backup": backup, "keyring": keyring})
    assert response.status_code == 200
    assert response.json()["configured_store_dir"] == str(recovery)
    assert response.json()["restart_required"] is True
    assert inspect_policy_store(recovery, keyring)["events"] == inspect_policy_store(store, keyring)["events"]
    occupied = TestClient(app).post("/v1/policy-store/restore", json={"backup": backup, "keyring": keyring})
    assert occupied.status_code == 409

    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(recovery))
    active = TestClient(app).post("/v1/policy-store/inspect", json={"keyring": keyring})
    assert active.status_code == 200
    assert active.json()["current_publication_hash"] == publication["publication_hash"]

    monkeypatch.setenv("GROUNDED_POLICY_STORE_RESTORE_DIR", str(recovery / "nested"))
    overlap = TestClient(app).post("/v1/policy-store/restore", json={"backup": backup, "keyring": keyring})
    assert overlap.status_code == 503


def test_published_claim_diagnostic_uses_verified_historical_policy(signed_policy_case, tmp_path, monkeypatch):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)
    store = tmp_path / "policy-store-for-diagnostic"
    install_publication(store, artifact, keyring)
    timestamp = inspect_policy_store(store, keyring)["events"][0]["recorded_at"]
    claim = {"subject": "customer", "action": "receive_refund", "object": "item",
             "conditions": deepcopy(rule_set["rules"][0]["conditions"])}
    registry = json.loads((Path(__file__).resolve().parents[1] / "examples/refunds/required-facts.json").read_text(encoding="utf-8"))

    result = diagnose_published_claim_at(store, timestamp, keyring, claim, registry)
    assert result["diagnostic_status"] == "UNVERIFIED_STRUCTURED_CLAIM_CANDIDATE"
    assert result["policy_resolution"]["publication_hash"] == artifact["publication_hash"]
    assert result["policy_resolution"]["activation_event"]["recorded_at"] == timestamp
    assert result["policy_resolution"]["policy_as_of"] == timestamp[:10]
    assert result["policy_resolution"]["signature_verification"] == "verified_against_caller_supplied_keyring"
    assert result["claim_diagnostic"]["diagnostic_verdict"] == "SUPPORTED"
    assert result["natural_language_mapping_verified"] is False
    assert result["registry_review_verified"] is False

    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(store))
    response = TestClient(app).post("/v1/policy-store/claim-diagnostic", json={
        "timestamp": timestamp, "keyring": keyring, "claim": claim, "registry": registry,
    })
    assert response.status_code == 200
    assert response.json()["claim_diagnostic"]["diagnostic_verdict"] == "SUPPORTED"

    input_paths = {}
    for name, value in {"claim": claim, "registry": registry, "keyring": keyring}.items():
        input_paths[name] = tmp_path / f"published-diagnostic-{name}.json"
        input_paths[name].write_text(json.dumps(value), encoding="utf-8")
    cli_result = CliRunner().invoke(cli_app, [
        "diagnose-published-claim", "--claim", str(input_paths["claim"]),
        "--registry", str(input_paths["registry"]), "--keyring", str(input_paths["keyring"]),
        "--store", str(store), "--at", timestamp,
    ])
    assert cli_result.exit_code == 0, cli_result.output
    assert json.loads(cli_result.output)["claim_diagnostic"]["diagnostic_verdict"] == "SUPPORTED"


def test_policy_store_cli_installs_and_inspects_publication(signed_policy_case, tmp_path, monkeypatch):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)
    artifact_path = tmp_path / "publication.json"
    keyring_path = tmp_path / "keyring.json"
    store_path = tmp_path / "store"
    monkeypatch.setenv("GROUNDED_API_URL", "https://unused.example/")
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    keyring_path.write_text(json.dumps(keyring), encoding="utf-8")
    runner = CliRunner()

    installed = runner.invoke(cli_app, [
        "install-publication", str(artifact_path), "--keyring", str(keyring_path), "--store", str(store_path),
    ])
    assert installed.exit_code == 0, installed.output
    assert json.loads(installed.output)["action"] == "publish"
    inspected = runner.invoke(cli_app, [
        "inspect-policy-store", "--keyring", str(keyring_path), "--store", str(store_path),
    ])
    assert inspected.exit_code == 0, inspected.output
    inspected_body = json.loads(inspected.output)
    assert inspected_body["valid"] is True
    resolved = runner.invoke(cli_app, [
        "resolve-publication", "--keyring", str(keyring_path), "--store", str(store_path),
        "--at", inspected_body["events"][0]["recorded_at"],
    ])
    assert resolved.exit_code == 0, resolved.output
    assert json.loads(resolved.output)["publication"]["publication_hash"] == artifact["publication_hash"]


def test_policy_store_cli_routes_history_operations_to_authenticated_api(monkeypatch, tmp_path):
    keyring_path = tmp_path / "keyring.json"
    publication_path = tmp_path / "publication.json"
    anchor_input_path = tmp_path / "anchor-input.json"
    backup_input_path = tmp_path / "backup-input.json"
    claim_path = tmp_path / "claim.json"
    registry_path = tmp_path / "registry.json"
    answer_path = tmp_path / "answer.txt"
    keyring_path.write_text(json.dumps({"reviewers": {}}), encoding="utf-8")
    publication_path.write_text(json.dumps({"publication_hash": "sha256:" + "a" * 64}), encoding="utf-8")
    anchor = {"schema_version": "0.1", "anchor_hash": "sha256:" + "b" * 64,
              "event_count": 0, "event_hash": "sha256:" + "c" * 64, "anchor_date": "2026-12-14"}
    backup = {"schema_version": "0.1", "backup_hash": "sha256:" + "d" * 64,
              "events": [], "publications": []}
    anchor_input_path.write_text(json.dumps(anchor), encoding="utf-8")
    backup_input_path.write_text(json.dumps(backup), encoding="utf-8")
    claim_path.write_text(json.dumps({"claim": "Refunds are available."}), encoding="utf-8")
    registry_path.write_text(json.dumps({"schema_version": "0.1", "facts": []}), encoding="utf-8")
    answer_path.write_text("Refunds are available.\n", encoding="utf-8")

    class RemotePolicyClient:
        calls = []

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def __getattr__(self, name):
            def invoke(*args, **kwargs):
                self.calls.append((name, args, kwargs))
                if name == "backup_policy_store":
                    return backup
                if name == "create_policy_store_anchor":
                    return anchor
                return {"operation": name}
            return invoke

    monkeypatch.delenv("GROUNDED_API_URL", raising=False)
    monkeypatch.setattr(cli_module, "_batch_client", lambda url: RemotePolicyClient())
    runner = CliRunner()
    base = ["--keyring", str(keyring_path), "--base-url", "https://grounded.example/"]
    commands = [
        ["install-publication", str(publication_path), *base, "--idempotency-key", "install-1"],
        ["activate-publication", "sha256:" + "a" * 64, *base, "--idempotency-key", "activate-1"],
        ["inspect-policy-store", *base],
        ["backup-policy-store", *base, "--out", str(tmp_path / "backup-output.json")],
        ["anchor-policy-store", *base, "--date", "2026-12-14", "--out", str(tmp_path / "anchor-output.json")],
        ["verify-policy-store-anchor", str(anchor_input_path), *base],
        ["restore-policy-store", str(backup_input_path), *base, "--idempotency-key", "restore-1"],
        ["resolve-publication", *base, "--at", "2026-12-14T12:00:00Z"],
        ["diagnose-published-claim", "--claim", str(claim_path), "--registry", str(registry_path),
         *base, "--at", "2026-12-14T12:00:00Z"],
        ["diagnose-published-phrase", "--answer", str(answer_path), *base, "--at", "2026-12-14T12:00:00Z"],
    ]
    for command in commands:
        result = runner.invoke(cli_app, command)
        assert result.exit_code == 0, f"{command[0]}: {result.output}"

    assert [name for name, _, _ in RemotePolicyClient.calls] == [
        "install_policy_publication", "activate_policy_publication", "inspect_policy_store",
        "backup_policy_store", "create_policy_store_anchor", "verify_policy_store_anchor",
        "restore_policy_store", "resolve_policy_publication", "diagnose_published_claim",
        "diagnose_published_phrase",
    ]
    assert RemotePolicyClient.calls[0][2]["idempotency_key"] == "install-1"
    assert RemotePolicyClient.calls[6][2]["idempotency_key"] == "restore-1"

    class UnavailablePolicyClient(RemotePolicyClient):
        def inspect_policy_store(self, *_):
            raise cli_module.GroundedTransportError("service unavailable")

    monkeypatch.setattr(cli_module, "_batch_client", lambda url: UnavailablePolicyClient())
    failed = runner.invoke(cli_app, ["inspect-policy-store", *base])
    assert failed.exit_code == 3
    assert "service unavailable" in failed.output


def test_policy_store_api_uses_only_configured_absolute_directory(signed_policy_case, tmp_path, monkeypatch):
    snapshot, rule_set, keyring, approvals, _ = signed_policy_case
    artifact = create_publication(snapshot, rule_set, approvals, keyring)
    client = TestClient(app)
    monkeypatch.delenv("GROUNDED_POLICY_STORE_DIR", raising=False)
    assert client.post("/v1/policy-store/inspect", json={"keyring": keyring}).status_code == 503

    store = tmp_path / "configured-store"
    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", str(store))
    installed = client.post("/v1/policy-store/install", json={"publication": artifact, "keyring": keyring})
    assert installed.status_code == 200
    inspected = client.post("/v1/policy-store/inspect", json={"keyring": keyring})
    assert inspected.status_code == 200
    assert inspected.json()["current_publication_hash"] == artifact["publication_hash"]
    resolved = client.post("/v1/policy-store/resolve", json={
        "keyring": keyring, "timestamp": inspected.json()["events"][0]["recorded_at"],
    })
    assert resolved.status_code == 200
    assert resolved.json()["publication"]["publication_hash"] == artifact["publication_hash"]
    invalid_time = client.post("/v1/policy-store/resolve", json={
        "keyring": keyring, "timestamp": "2026-12-10T12:00:00",
    })
    assert invalid_time.status_code == 422
    activation = client.post("/v1/policy-store/activate", json={
        "publication_hash": artifact["publication_hash"], "keyring": keyring,
    })
    assert activation.status_code == 200
    assert activation.json()["action"] == "unchanged"

    monkeypatch.setenv("GROUNDED_POLICY_STORE_DIR", "relative/store")
    assert client.post("/v1/policy-store/inspect", json={"keyring": keyring}).status_code == 503
