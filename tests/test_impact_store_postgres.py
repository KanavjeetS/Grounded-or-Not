from __future__ import annotations

import os
import json
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI

from grounded import impact_store_postgres


pytestmark = pytest.mark.skipif(
    not os.environ.get("GROUNDED_IMPACT_REVIEW_DATABASE_URL"),
    reason="PostgreSQL impact store integration requires its dedicated service database.",
)


def candidate_review(snapshot_id: str = "snapshot-a") -> dict[str, object]:
    return {"snapshot_id": snapshot_id, "dependencies": {
        "method": "candidate_evidence_closure", "coverage_verified": False,
        "claims": [{"claim_id": "claim-1", "clauses": ["policy/refund"], "rules": []}],
    }}


def test_postgres_impact_store_is_tenant_isolated_and_deduplicates():
    tenant_a, tenant_b = f"tenant-{uuid4().hex[:12]}", f"tenant-{uuid4().hex[:12]}"
    review = candidate_review()
    review["answer"] = "Sensitive answer text must not be persisted."

    first = impact_store_postgres.store_impact_review(tenant_a, review)
    duplicate = impact_store_postgres.store_impact_review(tenant_a, review)
    other_tenant = impact_store_postgres.store_impact_review(tenant_b, review)

    assert first["inserted"] is True
    assert duplicate == {**first, "inserted": False}
    assert other_tenant["inserted"] is True
    assert impact_store_postgres.load_impact_reviews(tenant_a, "snapshot-a") == [candidate_review()]
    assert impact_store_postgres.load_impact_reviews(tenant_b, "snapshot-a") == [candidate_review()]

    with impact_store_postgres._connect(tenant_a) as connection:
        visible_tenants = connection.execute(
            "SELECT DISTINCT tenant_id FROM grounded_impact_reviews WHERE snapshot_id = %s", ("snapshot-a",),
        ).fetchall()
    assert visible_tenants == [{"tenant_id": tenant_a}]


def test_postgres_impact_store_runtime_role_cannot_mutate_or_delete_reviews():
    import psycopg

    tenant_id = f"tenant-{uuid4().hex[:12]}"
    stored = impact_store_postgres.store_impact_review(tenant_id, candidate_review())
    with impact_store_postgres._connect(tenant_id) as connection:
        with pytest.raises(psycopg.Error):
            connection.execute("UPDATE grounded_impact_reviews SET snapshot_id = %s WHERE digest = %s",
                               ("snapshot-changed", stored["digest"]))
        with pytest.raises(psycopg.Error):
            connection.execute("DELETE FROM grounded_impact_reviews WHERE digest = %s", (stored["digest"],))


def test_postgres_impact_store_retention_uses_audited_tenant_scoped_function():
    import psycopg

    tenant_id = f"tenant-{uuid4().hex[:12]}"
    impact_store_postgres.store_impact_review(tenant_id, candidate_review())
    with impact_store_postgres._connect(tenant_id) as connection:
        cutoff = connection.execute(
            "SELECT recorded_at FROM grounded_impact_reviews WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()["recorded_at"]
    assert cutoff < datetime.now(timezone.utc)

    assert impact_store_postgres.delete_impact_reviews_before(tenant_id, cutoff, limit=1) == 1
    assert impact_store_postgres.load_impact_reviews(tenant_id, "snapshot-a") == []
    with impact_store_postgres._connect(tenant_id) as connection:
        usage = connection.execute(
            "SELECT review_count, payload_bytes FROM grounded_impact_review_meta WHERE tenant_id = %s",
            (tenant_id,),
        ).fetchone()
        assert usage == {"review_count": 0, "payload_bytes": 0}
        with pytest.raises(psycopg.Error):
            connection.execute("SELECT * FROM grounded_impact_review_retention_audit")

    import os

    migration_dsn = os.environ.get("GROUNDED_IMPACT_REVIEW_MIGRATION_DATABASE_URL")
    assert migration_dsn
    with psycopg.connect(migration_dsn) as connection:
        connection.execute("SELECT set_config('grounded.tenant_id', %s, false)", (tenant_id,))
        events = connection.execute(
            "SELECT tenant_id, digest, snapshot_id FROM grounded_impact_review_retention_audit "
            "WHERE tenant_id = %s ORDER BY event_id DESC LIMIT 1",
            (tenant_id,),
        ).fetchone()
    assert events is not None and events[0] == tenant_id and events[2] == "snapshot-a"

    with pytest.raises(ValueError, match="timezone-aware"):
        impact_store_postgres.delete_impact_reviews_before(tenant_id, datetime.now())
    with pytest.raises(ValueError, match="past"):
        impact_store_postgres.delete_impact_reviews_before(
            tenant_id, datetime.now(timezone.utc) + timedelta(seconds=1),
        )
    with pytest.raises(ValueError, match="limit"):
        impact_store_postgres.delete_impact_reviews_before(tenant_id, cutoff, limit=0)


def test_postgres_legal_holds_are_tenant_scoped_and_excluded_from_retention():
    tenant_id, other_tenant = f"tenant-{uuid4().hex[:12]}", f"tenant-{uuid4().hex[:12]}"
    stored = impact_store_postgres.store_impact_review(tenant_id, candidate_review())
    impact_store_postgres.store_impact_review(other_tenant, candidate_review())
    with impact_store_postgres._connect(tenant_id) as connection:
        cutoff = connection.execute(
            "SELECT recorded_at FROM grounded_impact_reviews WHERE tenant_id = %s AND digest = %s",
            (tenant_id, stored["digest"]),
        ).fetchone()["recorded_at"]

    placed = impact_store_postgres.place_impact_review_hold(
        tenant_id, stored["digest"], "Preserve for investigation", "legal-key",
    )
    assert placed["held"] is True and placed["changed"] is True
    assert impact_store_postgres.list_impact_review_holds(tenant_id)[0]["digest"] == stored["digest"]
    assert impact_store_postgres.list_impact_review_holds(other_tenant) == []
    assert impact_store_postgres.delete_impact_reviews_before(tenant_id, cutoff) == 0
    with impact_store_postgres._connect(tenant_id) as connection:
        import psycopg

        with pytest.raises(psycopg.Error):
            connection.execute("SELECT * FROM grounded_impact_review_hold_audit")

    released = impact_store_postgres.release_impact_review_hold(
        tenant_id, stored["digest"], "Investigation closed", "legal-key",
    )
    assert released["held"] is False and released["changed"] is True
    history = impact_store_postgres.list_impact_review_hold_audit(tenant_id)
    assert [event["action"] for event in history] == ["released", "placed"]
    assert impact_store_postgres.list_impact_review_hold_audit(other_tenant) == []
    assert impact_store_postgres.delete_impact_reviews_before(tenant_id, cutoff) == 1
    deleted = impact_store_postgres.list_impact_review_retention_audit(tenant_id)
    assert deleted[0]["digest"] == stored["digest"]
    assert impact_store_postgres.list_impact_review_retention_audit(other_tenant) == []


def test_postgres_impact_store_enforces_per_tenant_write_quota(monkeypatch):
    tenant_id = f"tenant-{uuid4().hex[:12]}"
    impact_store_postgres.store_impact_review(tenant_id, candidate_review())
    monkeypatch.setattr(impact_store_postgres, "_MAX_STORED_REVIEWS", 1)

    with pytest.raises(RuntimeError, match="total record limit"):
        impact_store_postgres.store_impact_review(tenant_id, candidate_review("snapshot-b"))


def test_postgres_impact_store_rejects_invalid_tenant_before_database_access():
    with pytest.raises(ValueError, match="tenant ID"):
        impact_store_postgres.load_impact_reviews("../other", "snapshot-a")


def test_postgres_impact_store_api_uses_authenticated_tenant_for_read_and_write(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from grounded.api import (ImpactReviewDeleteResponse, ImpactReviewListResponse, ImpactReviewStoreResponse,
                              delete_impact_reviews, get_impact_reviews, save_impact_review)
    from grounded.request_auth import APIKeyAuthMiddleware

    token_a, token_b = "tenant-api-token-a-" + uuid4().hex, "tenant-api-token-b-" + uuid4().hex
    key_config = tmp_path / "tenant-api-keys.json"
    key_config.write_text(json.dumps({"schema_version": "1", "keys": [
        {"key_id": "impact-a", "tenant_id": "impact-tenant-a",
         "token_sha256": sha256(token_a.encode("ascii")).hexdigest(), "scopes": ["policy:prepare", "policy:read"]},
        {"key_id": "impact-b", "tenant_id": "impact-tenant-b",
         "token_sha256": sha256(token_b.encode("ascii")).hexdigest(), "scopes": ["policy:prepare", "policy:read"]},
    ]}), encoding="utf-8")
    monkeypatch.delenv("GROUNDED_API_KEY", raising=False)
    monkeypatch.setenv("GROUNDED_API_TENANT_KEYS_FILE", str(key_config))
    app = FastAPI()
    app.add_api_route("/v1/impact-reviews", save_impact_review, methods=["POST"],
                      response_model=ImpactReviewStoreResponse)
    app.add_api_route("/v1/impact-reviews", get_impact_reviews, methods=["GET"],
                      response_model=ImpactReviewListResponse)
    app.add_api_route("/v1/impact-reviews", delete_impact_reviews, methods=["DELETE"],
                      response_model=ImpactReviewDeleteResponse)
    app.add_middleware(APIKeyAuthMiddleware)

    with TestClient(app) as client:
        saved = client.post("/v1/impact-reviews", headers={"authorization": f"Bearer {token_a}"},
                            json={"review": candidate_review()})
        saved_other = client.post("/v1/impact-reviews", headers={"authorization": f"Bearer {token_b}"},
                                  json={"review": candidate_review()})
        own = client.get("/v1/impact-reviews?snapshot_id=snapshot-a",
                         headers={"authorization": f"Bearer {token_a}"})
        other = client.get("/v1/impact-reviews?snapshot_id=snapshot-a",
                           headers={"authorization": f"Bearer {token_b}"})
        pruned = client.delete("/v1/impact-reviews?before=2000-01-01T00:00:00Z",
                               headers={"authorization": f"Bearer {token_a}"})
        other_after_prune = client.get("/v1/impact-reviews?snapshot_id=snapshot-a",
                                       headers={"authorization": f"Bearer {token_b}"})

    assert saved.status_code == 200 and saved_other.status_code == 200
    assert saved.json()["inserted"] is True
    assert own.status_code == 200 and own.json()["reviews"] == [candidate_review()]
    assert other.status_code == 200 and other.json()["reviews"] == [candidate_review()]
    assert pruned.status_code == 200 and pruned.json()["deleted"] == 0
    assert pruned.json()["audit_recorded"] is False
    assert other_after_prune.status_code == 200 and other_after_prune.json()["reviews"] == [candidate_review()]
