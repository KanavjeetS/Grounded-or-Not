from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from grounded import batch_jobs


@pytest.fixture
def isolated_batch_store(tmp_path, monkeypatch):
    monkeypatch.delenv("GROUNDED_BATCH_DATABASE_URL", raising=False)
    monkeypatch.delenv("GROUNDED_BATCH_WORKER_DATABASE_URL", raising=False)
    monkeypatch.delenv("GROUNDED_BATCH_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("GROUNDED_BATCH_STORE_DIR", str(tmp_path / "batches"))
    monkeypatch.delenv("GROUNDED_BATCH_RETENTION_DAYS", raising=False)
    batch_jobs.set_webhook_tenants(set())
    return batch_jobs


def test_batch_submission_is_idempotent_and_isolated_by_tenant(isolated_batch_store):
    key_hash = "a" * 64
    request_hash = "b" * 64
    request_json = '{"answer":"A private answer"}'

    batch_id = isolated_batch_store.create_batch(
        "tenant-a", [request_json], idempotency_key_hash=key_hash, request_hash=request_hash,
    )

    assert isolated_batch_store.create_batch(
        "tenant-a", [request_json], idempotency_key_hash=key_hash, request_hash=request_hash,
    ) == batch_id
    with pytest.raises(batch_jobs.BatchIdempotencyConflict):
        isolated_batch_store.create_batch(
            "tenant-a", ['{"answer":"different"}'], idempotency_key_hash=key_hash,
            request_hash="c" * 64,
        )
    assert isolated_batch_store.get_batch(batch_id, "tenant-a")["status"] == "queued"
    assert isolated_batch_store.get_batch(batch_id, "tenant-b") is None
    assert isolated_batch_store.batch_items(batch_id, "tenant-b") is None
    assert [item["batch_id"] for item in isolated_batch_store.list_batches("tenant-a")] == [batch_id]
    assert isolated_batch_store.list_batches("tenant-b") == []


def test_batch_worker_records_progress_and_terminal_failures(isolated_batch_store):
    batch_id = isolated_batch_store.create_batch("tenant-a", ["{}", "{}"])

    assert isolated_batch_store.start_batch(batch_id, "tenant-a") is True
    first = isolated_batch_store.claim_next_item(batch_id, "tenant-a")
    assert first == (1, "{}")
    isolated_batch_store.record_item_result(
        batch_id, "tenant-a", 1, result_json='{"answer_verdict":"GROUNDED"}', error_code=None,
    )
    assert isolated_batch_store.finish_batch(batch_id, "tenant-a") == "queued"

    assert isolated_batch_store.start_batch(batch_id, "tenant-a") is True
    second = isolated_batch_store.claim_next_item(batch_id, "tenant-a")
    assert second == (2, "{}")
    isolated_batch_store.record_item_result(
        batch_id, "tenant-a", 2, result_json=None, error_code="verification_failed",
    )
    assert isolated_batch_store.finish_batch(batch_id, "tenant-a") == "completed_with_errors"

    summary = isolated_batch_store.get_batch(batch_id, "tenant-a")
    assert summary is not None
    assert (summary["succeeded"], summary["failed"], summary["pending"], summary["running"]) == (1, 1, 0, 0)
    assert [item["status"] for item in isolated_batch_store.batch_items(batch_id, "tenant-a")] == [
        "succeeded", "failed",
    ]
    assert isolated_batch_store.delete_batch(batch_id, "tenant-a") is True
    assert isolated_batch_store.get_batch(batch_id, "tenant-a") is None


def test_queued_cancellation_emits_only_batch_metadata_to_webhook_outbox(isolated_batch_store):
    isolated_batch_store.set_webhook_tenants({"tenant-a"})
    batch_id = isolated_batch_store.create_batch("tenant-a", ['{"answer":"private text"}'])

    result = isolated_batch_store.cancel_batch(batch_id, "tenant-a")
    assert result is not None
    assert result["status"] == "cancelled"
    assert result["cancel_requested"] is True

    event = isolated_batch_store.claim_webhook_event()
    assert event is not None
    payload = json.loads(event["payload_json"])
    assert payload == {
        "event_id": event["event_id"],
        "event_type": "batch.completed",
        "tenant_id": "tenant-a",
        "batch_id": batch_id,
        "status": "cancelled",
        "total": 1,
        "succeeded": 0,
        "failed": 0,
        "completed_at": payload["completed_at"],
    }
    assert "private text" not in event["payload_json"]

    isolated_batch_store.finish_webhook_event(event["event_id"], error_code="timeout")
    delivery = isolated_batch_store.get_batch(batch_id, "tenant-a")["webhook_delivery"]
    assert delivery["status"] == "pending"
    assert delivery["attempts"] == 1


def test_concurrent_duplicate_submissions_create_one_durable_batch(isolated_batch_store):
    def submit(_: int) -> str:
        return isolated_batch_store.create_batch(
            "tenant-a", ['{"question":"same request"}'],
            idempotency_key_hash="d" * 64, request_hash="e" * 64,
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        batch_ids = list(executor.map(submit, range(8)))

    assert len(set(batch_ids)) == 1
    assert len(isolated_batch_store.list_batches("tenant-a")) == 1


def test_parallel_workers_claim_distinct_batch_items(isolated_batch_store):
    batch_id = isolated_batch_store.create_batch("tenant-a", ["{}"] * 8)
    assert isolated_batch_store.start_batch(batch_id, "tenant-a") is True

    def claim(_: int) -> tuple[int, str] | None:
        return isolated_batch_store.claim_next_item(batch_id, "tenant-a")

    with ThreadPoolExecutor(max_workers=8) as executor:
        claimed = list(executor.map(claim, range(8)))

    assert sorted(item[0] for item in claimed if item is not None) == list(range(1, 9))
    assert all(item is not None for item in claimed)
    summary = isolated_batch_store.get_batch(batch_id, "tenant-a")
    assert summary is not None
    assert summary["running"] == 8


def test_expired_worker_lease_requeues_work_and_rejects_stale_owner(isolated_batch_store):
    batch_id = isolated_batch_store.create_batch("tenant-a", ["{}", "{}"])
    claimed = isolated_batch_store.claim_queued_batch("worker-old")
    assert claimed == (batch_id, "tenant-a")
    assert isolated_batch_store.claim_next_item(
        batch_id, "tenant-a", worker_id="worker-old",
    ) == (1, "{}")

    connection = isolated_batch_store._connect()
    try:
        connection.execute(
            "UPDATE verification_batches SET lease_expires_at = ? WHERE batch_id = ?",
            ("2000-01-01T00:00:00.000000Z", batch_id),
        )
    finally:
        connection.close()

    assert isolated_batch_store.recover_pending_batches() == [(batch_id, "tenant-a")]
    assert isolated_batch_store.claim_queued_batch("worker-new") == (batch_id, "tenant-a")
    assert isolated_batch_store.claim_next_item(
        batch_id, "tenant-a", worker_id="worker-old",
    ) is None
    assert isolated_batch_store.claim_next_item(
        batch_id, "tenant-a", worker_id="worker-new",
    ) == (1, "{}")
    with pytest.raises(isolated_batch_store.BatchStoreError):
        isolated_batch_store.record_item_result(
            batch_id, "tenant-a", 1, result_json='{"stale":true}', error_code=None,
            worker_id="worker-old",
        )

    isolated_batch_store.record_item_result(
        batch_id, "tenant-a", 1, result_json='{"current":true}', error_code=None,
        worker_id="worker-new",
    )
    assert isolated_batch_store.finish_batch(
        batch_id, "tenant-a", worker_id="worker-new",
    ) == "queued"
