import json
import os
import re
import stat
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import grounded.impact_store as impact_store
from grounded.impact_store import (
    delete_impact_reviews_before, list_impact_review_hold_audit, list_impact_review_holds,
    list_impact_review_retention_audit, load_impact_reviews,
    place_impact_review_hold, release_impact_review_hold, store_impact_review,
)


def candidate_review(snapshot_id: str = "snapshot-a") -> dict[str, object]:
    return {"snapshot_id": snapshot_id, "dependencies": {
        "method": "candidate_evidence_closure", "coverage_verified": False,
        "claims": [{"claim_id": "claim-1", "clauses": ["policy/refund"], "rules": []}],
    }}


def test_impact_store_appends_deduplicates_and_filters_by_snapshot(tmp_path):
    database = tmp_path / "state" / "impact-reviews.sqlite3"
    review = candidate_review()
    review["answer"] = "Sensitive answer text must not be stored."

    first = store_impact_review(database, review)
    second = store_impact_review(database, review)
    store_impact_review(database, candidate_review("snapshot-b"))

    assert first["inserted"] is True
    assert second == {**first, "inserted": False}
    assert load_impact_reviews(database, "snapshot-a") == [candidate_review()]
    assert load_impact_reviews(database, "snapshot-b") == [candidate_review("snapshot-b")]
    assert load_impact_reviews(database, "snapshot-missing") == []
    if os.name == "posix":
        assert stat.S_IMODE(database.stat().st_mode) & 0o077 == 0


def test_impact_store_rejects_mutation_and_detects_out_of_band_tampering(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    stored = store_impact_review(database, review)

    with sqlite3.connect(database) as connection:
        with pytest.raises(sqlite3.OperationalError, match="impact_retention_enabled"):
            connection.execute("DELETE FROM impact_reviews WHERE digest = ?", (stored["digest"],))
        connection.execute("DROP TRIGGER impact_reviews_no_update")
        changed = candidate_review()
        changed["dependencies"]["claims"][0]["clauses"] = ["policy/changed"]  # type: ignore[index]
        connection.execute("UPDATE impact_reviews SET payload = ? WHERE digest = ?",
                           (json.dumps(changed, separators=(",", ":")), stored["digest"]))

    with pytest.raises(ValueError, match="integrity check failed"):
        load_impact_reviews(database, review["snapshot_id"])


def test_impact_retention_deletes_bounded_pages_and_keeps_append_only_audit(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    first = store_impact_review(database, candidate_review("snapshot-a"))
    second = store_impact_review(database, candidate_review("snapshot-b"))
    assert first["inserted"] is True and second["inserted"] is True
    assert delete_impact_reviews_before(database, datetime.now(timezone.utc) - timedelta(days=1)) == 0
    with sqlite3.connect(database) as connection:
        recorded_at = connection.execute("SELECT MAX(recorded_at) FROM impact_reviews").fetchone()[0]
    cutoff = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
    assert cutoff < datetime.now(timezone.utc)

    assert delete_impact_reviews_before(database, cutoff, limit=1) == 1
    remaining = sum(len(load_impact_reviews(database, snapshot)) for snapshot in ("snapshot-a", "snapshot-b"))
    assert remaining == 1
    assert delete_impact_reviews_before(database, cutoff, limit=1) == 1
    assert sum(len(load_impact_reviews(database, snapshot)) for snapshot in ("snapshot-a", "snapshot-b")) == 0

    with sqlite3.connect(database) as connection:
        events = connection.execute(
            "SELECT digest FROM impact_review_retention_audit ORDER BY digest",
        ).fetchall()
        assert events == [(first["digest"],), (second["digest"],)]
        assert connection.execute(
            "SELECT review_count, payload_bytes FROM impact_store_meta WHERE singleton = 1",
        ).fetchone() == (0, 0)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM impact_review_retention_audit")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE impact_review_retention_audit SET digest = ? WHERE event_id = 1",
                               (first["digest"],))
        with pytest.raises(sqlite3.OperationalError, match="impact_retention_enabled"):
            connection.execute(
                "INSERT INTO impact_review_retention_audit(digest, snapshot_id, recorded_at, deleted_at) "
                "VALUES (?, ?, ?, ?)", (first["digest"], "snapshot-a", "1999-01-01Z", "2000-01-01Z"),
            )

    with pytest.raises(ValueError, match="timezone-aware"):
        delete_impact_reviews_before(database, datetime.now())
    with pytest.raises(ValueError, match="past"):
        delete_impact_reviews_before(database, datetime.now(timezone.utc) + timedelta(seconds=1))
    with pytest.raises(ValueError, match="limit"):
        delete_impact_reviews_before(database, cutoff, limit=0)


def test_legal_hold_excludes_review_from_retention_until_audited_release(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    stored = store_impact_review(database, candidate_review())
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER impact_reviews_no_update")
        connection.execute("UPDATE impact_reviews SET recorded_at = '1999-01-01T00:00:00Z'")
        connection.execute(
            "CREATE TRIGGER impact_reviews_no_update BEFORE UPDATE ON impact_reviews BEGIN "
            "SELECT RAISE(ABORT, 'impact review records are append-only'); END"
        )

    placed = place_impact_review_hold(database, stored["digest"], "Preserve for investigation", "tenant-admin")
    assert placed["held"] is True and placed["changed"] is True
    assert placed["actor"] == "tenant-admin"
    assert list_impact_review_holds(database) == [{
        "digest": stored["digest"], "reason": "Preserve for investigation", "actor": "tenant-admin",
        "occurred_at": placed["occurred_at"], "held": True,
    }]
    cutoff = datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert delete_impact_reviews_before(database, cutoff) == 0
    repeated = place_impact_review_hold(database, stored["digest"], "ignored duplicate reason", "another-key")
    assert repeated["changed"] is False
    assert repeated["reason"] == "Preserve for investigation"

    released = release_impact_review_hold(database, stored["digest"], "Investigation closed", "tenant-admin")
    assert released["held"] is False and released["changed"] is True
    assert list_impact_review_holds(database) == []
    assert delete_impact_reviews_before(database, cutoff) == 1
    with sqlite3.connect(database) as connection:
        events = connection.execute(
            "SELECT action, reason, actor FROM impact_review_hold_audit ORDER BY event_id"
        ).fetchall()
    assert events == [
        ("placed", "Preserve for investigation", "tenant-admin"),
        ("released", "Investigation closed", "tenant-admin"),
    ]
    assert [event["action"] for event in list_impact_review_hold_audit(database)] == ["released", "placed"]
    assert list_impact_review_retention_audit(database)[0]["digest"] == stored["digest"]


def test_impact_retention_migrates_existing_sqlite_store_without_losing_reviews(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    store_impact_review(database, review)
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER impact_review_retention_audit_no_delete")
        connection.execute("DROP TRIGGER impact_review_retention_audit_no_update")
        connection.execute("DROP TRIGGER impact_review_retention_audit_guard_insert")
        connection.execute("DROP TRIGGER impact_reviews_retention_audit")
        connection.execute("DROP TRIGGER impact_reviews_delete_store_meta")
        connection.execute("DROP TABLE impact_review_retention_audit")
        connection.execute("PRAGMA user_version = 1")

    assert load_impact_reviews(database, "snapshot-a") == [review]
    with sqlite3.connect(database) as connection:
        recorded_at = connection.execute("SELECT recorded_at FROM impact_reviews").fetchone()[0]
    cutoff = datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
    assert delete_impact_reviews_before(database, cutoff) == 1
    assert load_impact_reviews(database, "snapshot-a") == []
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
        assert connection.execute("SELECT COUNT(*) FROM impact_review_retention_audit").fetchone()[0] == 1


def test_impact_store_validates_before_writing_and_rejects_invalid_limits(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    review["dependencies"]["coverage_verified"] = True  # type: ignore[index]
    with pytest.raises(ValueError, match="malformed"):
        store_impact_review(database, review)
    assert not database.exists()

    store_impact_review(database, candidate_review())
    with pytest.raises(ValueError, match="limit"):
        load_impact_reviews(database, "snapshot-a", limit=0)

    store_impact_review(database, {
        "snapshot_id": "snapshot-a", "dependencies": {
            "method": "candidate_evidence_closure", "coverage_verified": False,
            "claims": [{"claim_id": "claim-2", "clauses": [], "rules": []}],
        },
    })
    with pytest.raises(ValueError, match="refusing a partial"):
        load_impact_reviews(database, "snapshot-a", limit=1)


def test_impact_store_rejects_duplicate_json_keys_in_tampered_payload(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    stored = store_impact_review(database, review)
    tampered = json.dumps(review, separators=(",", ":")).replace('"snapshot_id":"snapshot-a"',
                                                                  '"snapshot_id":"snapshot-a","snapshot_id":"snapshot-a"')
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER impact_reviews_no_update")
        connection.execute("UPDATE impact_reviews SET payload = ? WHERE digest = ?", (tampered, stored["digest"]))

    with pytest.raises(ValueError, match="invalid review artifact"):
        load_impact_reviews(database, review["snapshot_id"])


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are not portable to Windows ACLs.")
def test_impact_store_refuses_group_or_world_readable_files(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    store_impact_review(database, candidate_review())
    database.chmod(0o644)

    with pytest.raises(ValueError, match="group or other users"):
        store_impact_review(database, candidate_review("snapshot-b"))
    with pytest.raises(ValueError, match="group or other users"):
        load_impact_reviews(database, "snapshot-a")


def test_impact_store_rejects_oversized_payload_before_creating_database(tmp_path, monkeypatch):
    database = tmp_path / "impact-reviews.sqlite3"
    monkeypatch.setattr(impact_store, "_MAX_REVIEW_BYTES", 100)

    with pytest.raises(ValueError, match="exceeds 100 bytes"):
        store_impact_review(database, candidate_review())
    assert not database.exists()


def test_impact_review_delete_api_is_tenant_scoped_and_requires_prepare_scope(tmp_path, monkeypatch):
    from hashlib import sha256
    import json

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from grounded.api import (
        ImpactReviewDeleteResponse, ImpactReviewHoldListResponse, ImpactReviewHoldReceipt,
        ImpactReviewHoldAuditResponse, ImpactReviewListResponse, ImpactReviewStoreResponse, delete_impact_reviews,
        ImpactReviewRetentionAuditResponse, get_impact_review_hold_audit, get_impact_review_holds,
        get_impact_review_retention_audit, get_impact_reviews, place_impact_review_legal_hold,
        release_impact_review_legal_hold, save_impact_review,
    )
    from grounded.request_auth import APIKeyAuthMiddleware

    token_a = "impact-retention-tenant-a-" + "a" * 40
    token_b = "impact-retention-tenant-b-" + "b" * 40
    token_c = "impact-retention-tenant-c-" + "c" * 40
    config = tmp_path / "tenant-keys.json"
    config.write_text(json.dumps({"schema_version": "1", "keys": [
        {"key_id": "retention-a", "tenant_id": "retention-a",
         "token_sha256": sha256(token_a.encode("ascii")).hexdigest(),
         "scopes": ["policy:prepare", "policy:read", "policy:retention"]},
        {"key_id": "retention-b", "tenant_id": "retention-b",
         "token_sha256": sha256(token_b.encode("ascii")).hexdigest(),
         "scopes": ["policy:prepare", "policy:read", "policy:retention"]},
        {"key_id": "retention-c", "tenant_id": "retention-c",
         "token_sha256": sha256(token_c.encode("ascii")).hexdigest(),
         "scopes": ["policy:read"]},
    ]}), encoding="utf-8")
    monkeypatch.setenv("GROUNDED_API_TENANT_KEYS_FILE", str(config))
    monkeypatch.setenv("GROUNDED_IMPACT_REVIEW_STORE_DIR", str(tmp_path / "stores"))
    monkeypatch.delenv("GROUNDED_IMPACT_REVIEW_DATABASE_URL", raising=False)

    app = FastAPI()
    app.add_api_route("/v1/impact-reviews", save_impact_review, methods=["POST"],
                      response_model=ImpactReviewStoreResponse)
    app.add_api_route("/v1/impact-reviews", get_impact_reviews, methods=["GET"],
                      response_model=ImpactReviewListResponse)
    app.add_api_route("/v1/impact-reviews", delete_impact_reviews, methods=["DELETE"],
                      response_model=ImpactReviewDeleteResponse)
    app.add_api_route("/v1/impact-reviews/holds", get_impact_review_holds, methods=["GET"],
                      response_model=ImpactReviewHoldListResponse)
    app.add_api_route("/v1/impact-reviews/holds/audit", get_impact_review_hold_audit, methods=["GET"],
                      response_model=ImpactReviewHoldAuditResponse)
    app.add_api_route("/v1/impact-reviews/retention/audit", get_impact_review_retention_audit, methods=["GET"],
                      response_model=ImpactReviewRetentionAuditResponse)
    app.add_api_route("/v1/impact-reviews/holds", place_impact_review_legal_hold, methods=["POST"],
                      response_model=ImpactReviewHoldReceipt)
    app.add_api_route("/v1/impact-reviews/holds/{digest}/release", release_impact_review_legal_hold,
                      methods=["POST"], response_model=ImpactReviewHoldReceipt)
    app.add_middleware(APIKeyAuthMiddleware)

    with TestClient(app) as client:
        headers_a = {"authorization": f"Bearer {token_a}"}
        headers_b = {"authorization": f"Bearer {token_b}"}
        saved_a = client.post("/v1/impact-reviews", headers=headers_a, json={"review": candidate_review()})
        saved_b = client.post("/v1/impact-reviews", headers=headers_b, json={"review": candidate_review()})
        assert saved_a.status_code == saved_b.status_code == 200, (saved_a.text, saved_b.text)
        digest_a = saved_a.json()["digest"]
        held = client.post("/v1/impact-reviews/holds", headers=headers_a,
                           json={"digest": digest_a, "reason": "Preserve for audit"})
        foreign_holds = client.get("/v1/impact-reviews/holds", headers=headers_b)
        denied_hold = client.get("/v1/impact-reviews/holds", headers={"authorization": f"Bearer {token_c}"})
        denied = client.delete("/v1/impact-reviews?before=2000-01-01T00:00:00Z",
                               headers={"authorization": f"Bearer {token_c}"})
        future = client.delete("/v1/impact-reviews?before=2999-01-01T00:00:00Z", headers=headers_a)
        db_a = tmp_path / "stores" / "retention-a" / "impact-reviews.sqlite3"
        with sqlite3.connect(db_a) as connection:
            connection.execute("DROP TRIGGER impact_reviews_no_update")
            connection.execute("UPDATE impact_reviews SET recorded_at = '1999-01-01T00:00:00Z'")
            connection.execute("CREATE TRIGGER impact_reviews_no_update BEFORE UPDATE ON impact_reviews BEGIN "
                               "SELECT RAISE(ABORT, 'impact review records are append-only'); END")
        held_prune = client.delete("/v1/impact-reviews?before=2000-01-01T00:00:00Z", headers=headers_a)
        released = client.post(f"/v1/impact-reviews/holds/{digest_a}/release", headers=headers_a,
                               json={"reason": "Audit finished"})
        history = client.get("/v1/impact-reviews/holds/audit", headers=headers_a)
        foreign_history = client.get("/v1/impact-reviews/holds/audit", headers=headers_b)
        result = client.delete("/v1/impact-reviews?before=2000-01-01T00:00:00Z", headers=headers_a)
        deletion_history = client.get("/v1/impact-reviews/retention/audit", headers=headers_a)
        foreign_deletion_history = client.get("/v1/impact-reviews/retention/audit", headers=headers_b)
        own_after_prune = client.get("/v1/impact-reviews?snapshot_id=snapshot-a", headers=headers_a)
        other = client.get("/v1/impact-reviews?snapshot_id=snapshot-a", headers=headers_b)

    assert saved_a.status_code == saved_b.status_code == 200
    assert denied.status_code == 403
    assert held.status_code == 200 and held.json()["actor"] == "retention-a"
    assert foreign_holds.status_code == 200 and foreign_holds.json()["count"] == 0
    assert denied_hold.status_code == 403
    assert future.status_code == 422
    assert held_prune.status_code == 200 and held_prune.json()["deleted"] == 0
    assert released.status_code == 200 and released.json()["held"] is False
    assert history.status_code == 200 and history.json()["count"] == 2
    assert foreign_history.status_code == 200 and foreign_history.json()["count"] == 0
    assert deletion_history.status_code == 200 and deletion_history.json()["count"] == 1
    assert foreign_deletion_history.status_code == 200 and foreign_deletion_history.json()["count"] == 0
    assert result.status_code == 200 and result.json()["deleted"] == 1
    assert own_after_prune.status_code == 200 and own_after_prune.json()["count"] == 0
    assert other.status_code == 200 and other.json()["count"] == 1
    with sqlite3.connect(db_a) as connection:
        assert connection.execute("SELECT COUNT(*) FROM impact_review_retention_audit").fetchone()[0] == 1


def test_cli_impact_review_prune_requires_confirmation_and_calls_bounded_api(monkeypatch):
    from typer.testing import CliRunner

    from grounded import cli as cli_module

    class StubClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def delete_impact_reviews_before(self, before, *, limit):
            assert before.isoformat() == "2000-01-01T00:00:00+00:00"
            assert limit == 2
            return {"schema_version": "0.1", "cutoff": "2000-01-01T00:00:00Z",
                    "deleted": 2, "audit_recorded": True}

    monkeypatch.setattr(cli_module, "_batch_client", lambda _url: StubClient())
    runner = CliRunner()
    args = ["impact-review-prune", "--before", "2000-01-01T00:00:00Z", "--limit", "2"]
    denied = runner.invoke(cli_module.app, args, color=False)
    result = runner.invoke(cli_module.app, [*args, "--confirm"], color=False)
    invalid = runner.invoke(cli_module.app, ["impact-review-prune", "--before", "not-a-date", "--confirm"],
                            color=False)

    plain_denied = re.sub(r"\x1b\[[0-9;]*m", "", denied.output)
    assert denied.exit_code == 2 and "--confirm" in plain_denied
    assert result.exit_code == 0 and '"deleted": 2' in result.output
    assert invalid.exit_code == 2 and "ISO 8601" in invalid.output
