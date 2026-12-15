from __future__ import annotations

from base64 import b64decode, b64encode
from copy import deepcopy
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from grounded.api import inspect_policy_store_history, install_policy_store_publication
from grounded.policy import compile_text_policies
from grounded.policy_signing import create_publication, prepare_approval
from grounded.policy_store import (
    PostgresPolicyStoreRoot,
    activate_publication,
    create_policy_store_anchor,
    export_policy_store,
    inspect_policy_store,
    install_publication,
    resolve_publication_at,
    restore_policy_store,
    verify_policy_store_anchor,
)
from grounded.policy_store_postgres import _connect
from grounded.request_auth import APIKeyAuthMiddleware


pytestmark = pytest.mark.skipif(
    not os.environ.get("GROUNDED_POLICY_STORE_DATABASE_URL"),
    reason="PostgreSQL policy store integration requires its dedicated service database.",
)


def _signed_publisher():
    base = Path(__file__).resolve().parents[1] / "examples/refunds"
    snapshot = compile_text_policies(base / "policies")
    rules = deepcopy(json.loads((base / "rules.json").read_text(encoding="utf-8")))
    reviewer_ids = ["reviewer-a", "reviewer-b"]
    for rule in rules["rules"]:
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

    def publish(as_of: str | None = None) -> dict[str, object]:
        prepared = prepare_approval(snapshot, rules, as_of)
        message = b64decode(prepared["message_base64"], validate=True)
        approvals = {
            "schema_version": "0.1", "bundle_hash": prepared["bundle_hash"],
            "merkle_root": prepared["merkle_root"],
            "approvals": [
                {"reviewer_id": reviewer_id, "signature": b64encode(key.sign(message)).decode("ascii")}
                for reviewer_id, key in private_keys.items()
            ],
        }
        return create_publication(snapshot, rules, approvals, keyring, as_of)

    return keyring, publish


def test_postgres_policy_store_preserves_signed_history_isolates_tenants_and_restores(monkeypatch):
    from grounded import policy_store_postgres

    class StartClock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return cls(2026, 12, 15, 12, 0, 0, tzinfo=UTC)

    monkeypatch.setattr(policy_store_postgres, "datetime", StartClock)
    keyring, publish = _signed_publisher()
    tenant_a, tenant_b = f"policy-{uuid4().hex[:16]}", f"policy-{uuid4().hex[:16]}"
    store_a, store_b = PostgresPolicyStoreRoot(tenant_a), PostgresPolicyStoreRoot(tenant_b)
    first, second = publish("2026-12-15"), publish("2026-12-16")

    installed_first = install_publication(store_a, first, keyring)
    installed_second = install_publication(store_a, second, keyring)
    assert installed_first["action"] == "publish"
    assert installed_second["event_count"] == 2
    assert installed_second["current_publication_hash"] == second["publication_hash"]

    history = inspect_policy_store(store_a, keyring)
    assert history["valid"] is True
    assert history["publication_count"] == 2
    assert resolve_publication_at(store_a, history["events"][0]["recorded_at"], keyring)["publication"]["publication_hash"] == first["publication_hash"]
    assert resolve_publication_at(store_a, history["events"][1]["recorded_at"], keyring)["publication"]["publication_hash"] == second["publication_hash"]
    rolled_back = activate_publication(store_a, first["publication_hash"], keyring)
    assert rolled_back["action"] == "activate"
    assert rolled_back["current_publication_hash"] == first["publication_hash"]

    with _connect(tenant_a) as connection:
        visible = connection.execute(
            "SELECT DISTINCT tenant_id FROM public.grounded_policy_events",
        ).fetchall()
    assert visible == [(tenant_a,)]
    with _connect(tenant_b) as connection:
        assert connection.execute(
            "SELECT tenant_id FROM public.grounded_policy_events WHERE tenant_id = %s", (tenant_a,),
        ).fetchall() == []
    assert inspect_policy_store(store_b, keyring)["event_count"] == 0
    with pytest.raises(ValueError, match="not in this policy store"):
        activate_publication(store_b, first["publication_hash"], keyring)

    backup = export_policy_store(store_a, keyring)
    assert len(backup["events"]) == 3
    restored = restore_policy_store(store_b, backup, keyring)
    assert restored["restored"] is True
    assert inspect_policy_store(store_b, keyring)["current_publication_hash"] == first["publication_hash"]
    with pytest.raises(FileExistsError, match="must be empty"):
        restore_policy_store(store_b, backup, keyring)

    class AnchorClock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return cls(2026, 12, 16, 12, 0, 0, tzinfo=UTC)

    monkeypatch.setattr(policy_store_postgres, "datetime", AnchorClock)
    anchor = create_policy_store_anchor(store_a, date(2026, 12, 15), keyring)
    assert verify_policy_store_anchor(store_a, anchor, keyring)["valid"] is True


def test_postgres_policy_store_runtime_role_cannot_mutate_or_cross_tenant_insert():
    import psycopg
    import rfc8785

    keyring, publish = _signed_publisher()
    tenant_a, tenant_b = f"policy-{uuid4().hex[:16]}", f"policy-{uuid4().hex[:16]}"
    artifact = publish()
    install_publication(PostgresPolicyStoreRoot(tenant_a), artifact, keyring)
    publication_hash = artifact["publication_hash"]

    with _connect(tenant_a) as connection:
        for statement, values in (
            ("UPDATE public.grounded_policy_publications SET payload = payload WHERE publication_hash = %s", (publication_hash,)),
            ("DELETE FROM public.grounded_policy_publications WHERE publication_hash = %s", (publication_hash,)),
            ("UPDATE public.grounded_policy_events SET payload = payload WHERE sequence = 1", ()),
            ("DELETE FROM public.grounded_policy_events WHERE sequence = 1", ()),
        ):
            with pytest.raises(psycopg.Error):
                connection.execute(statement, values)
        with pytest.raises(psycopg.Error):
            connection.execute(
                "INSERT INTO public.grounded_policy_publications (tenant_id, publication_hash, payload) "
                "VALUES (%s, %s, %s)",
                (tenant_b, publication_hash, rfc8785.dumps(artifact).decode("utf-8")),
            )


def test_postgres_policy_store_api_uses_authenticated_tenant_context(tmp_path, monkeypatch):
    token_a, token_b = "policy-store-token-a-" + uuid4().hex, "policy-store-token-b-" + uuid4().hex
    tenant_a, tenant_b = f"policy-{uuid4().hex[:16]}", f"policy-{uuid4().hex[:16]}"
    key_config = tmp_path / "tenant-api-keys.json"
    key_config.write_text(json.dumps({"schema_version": "1", "keys": [
        {"key_id": "policy-a", "tenant_id": tenant_a,
         "token_sha256": sha256(token_a.encode("ascii")).hexdigest(), "scopes": ["policy:install", "policy:read"]},
        {"key_id": "policy-b", "tenant_id": tenant_b,
         "token_sha256": sha256(token_b.encode("ascii")).hexdigest(), "scopes": ["policy:install", "policy:read"]},
    ]}), encoding="utf-8")
    monkeypatch.delenv("GROUNDED_API_KEY", raising=False)
    monkeypatch.delenv("GROUNDED_POLICY_STORE_DIR", raising=False)
    monkeypatch.setenv("GROUNDED_API_TENANT_KEYS_FILE", str(key_config))
    api = FastAPI()
    api.add_api_route("/v1/policy-store/install", install_policy_store_publication, methods=["POST"])
    api.add_api_route("/v1/policy-store/inspect", inspect_policy_store_history, methods=["POST"])
    api.add_middleware(APIKeyAuthMiddleware)
    keyring, publish = _signed_publisher()
    artifact = publish()

    with TestClient(api) as client:
        installed = client.post("/v1/policy-store/install", headers={"authorization": f"Bearer {token_a}"},
                                json={"publication": artifact, "keyring": keyring})
        own_history = client.post("/v1/policy-store/inspect", headers={"authorization": f"Bearer {token_a}"},
                                  json={"keyring": keyring})
        other_history = client.post("/v1/policy-store/inspect", headers={"authorization": f"Bearer {token_b}"},
                                    json={"keyring": keyring})

    assert installed.status_code == 200, installed.text
    assert own_history.status_code == 200 and own_history.json()["event_count"] == 1
    assert other_history.status_code == 200 and other_history.json()["event_count"] == 0
