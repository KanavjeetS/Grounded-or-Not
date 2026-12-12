from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from grounded import batch_jobs, batch_postgres


@pytest.fixture
def postgres_batch_store(monkeypatch):
    required = (
        "GROUNDED_BATCH_DATABASE_URL",
        "GROUNDED_BATCH_WORKER_DATABASE_URL",
        "GROUNDED_BATCH_MIGRATION_DATABASE_URL",
    )
    if any(not os.environ.get(name) for name in required):
        pytest.skip("PostgreSQL batch service is not configured.")
    batch_postgres.reset_schema_cache_for_tests()
    batch_jobs.set_webhook_tenants(set())
    connection = batch_jobs._connect()
    try:
        connection.execute("DELETE FROM verification_batches")
    finally:
        connection.close()
    return batch_jobs


def test_postgres_row_security_blocks_cross_tenant_batch_reads(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"
    other = f"tenant-{uuid4().hex}"
    postgres_batch_store.set_webhook_tenants({owner})
    batch_id = postgres_batch_store.create_batch(owner, ['{"answer":"private"}'])
    assert postgres_batch_store.cancel_batch(batch_id, owner) is not None

    assert postgres_batch_store.get_batch(batch_id, other) is None
    assert postgres_batch_store.batch_items(batch_id, other) is None

    connection = postgres_batch_store._connect(other)
    try:
        assert connection.execute(
            "SELECT batch_id FROM verification_batches WHERE batch_id = ?", (batch_id,),
        ).fetchone() is None
        assert connection.execute(
            "SELECT request_json FROM verification_batch_items WHERE batch_id = ?", (batch_id,),
        ).fetchone() is None
        assert connection.execute(
            "SELECT payload_json FROM verification_batch_webhook_events WHERE batch_id = ?", (batch_id,),
        ).fetchone() is None
    finally:
        connection.close()


def test_postgres_batch_worker_and_idempotency_use_durable_tenant_rows(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"
    key_hash = "a" * 64
    request_hash = "b" * 64
    batch_id = postgres_batch_store.create_batch(
        owner, ["{}", "{}"], idempotency_key_hash=key_hash, request_hash=request_hash,
    )
    assert postgres_batch_store.create_batch(
        owner, ["{}", "{}"], idempotency_key_hash=key_hash, request_hash=request_hash,
    ) == batch_id

    assert postgres_batch_store.start_batch(batch_id, owner) is True
    assert postgres_batch_store.claim_next_item(batch_id, owner) == (1, "{}")
    postgres_batch_store.record_item_result(
        batch_id, owner, 1, result_json='{"answer_verdict":"NEEDS_REVIEW"}', error_code=None,
    )
    assert postgres_batch_store.finish_batch(batch_id, owner) == "queued"

    connection = postgres_batch_store._connect()
    try:
        assert connection.execute(
            "SELECT tenant_id FROM verification_batch_items WHERE batch_id = ? AND ordinal = ?",
            (batch_id, 1),
        ).fetchone()["tenant_id"] == owner
    finally:
        connection.close()


def test_postgres_expired_worker_lease_reassigns_batch_safely(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"
    batch_id = postgres_batch_store.create_batch(owner, ["{}", "{}"])
    assert postgres_batch_store.claim_queued_batch("worker-old") == (batch_id, owner)
    assert postgres_batch_store.claim_next_item(
        batch_id, owner, worker_id="worker-old",
    ) == (1, "{}")

    connection = postgres_batch_store._connect()
    try:
        connection.execute(
            "UPDATE verification_batches SET lease_expires_at = ? WHERE batch_id = ?",
            ("2000-01-01T00:00:00.000000Z", batch_id),
        )
    finally:
        connection.close()

    assert postgres_batch_store.claim_queued_batch("worker-new") == (batch_id, owner)
    assert postgres_batch_store.claim_next_item(
        batch_id, owner, worker_id="worker-old",
    ) is None
    assert postgres_batch_store.claim_next_item(
        batch_id, owner, worker_id="worker-new",
    ) == (1, "{}")
    with pytest.raises(postgres_batch_store.BatchStoreError):
        postgres_batch_store.record_item_result(
            batch_id, owner, 1, result_json='{"stale":true}', error_code=None,
            worker_id="worker-old",
        )
    postgres_batch_store.record_item_result(
        batch_id, owner, 1, result_json='{"current":true}', error_code=None,
        worker_id="worker-new",
    )
    assert postgres_batch_store.finish_batch(
        batch_id, owner, worker_id="worker-new",
    ) == "queued"


def test_postgres_api_cancellation_reaches_external_worker(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"
    batch_id = postgres_batch_store.create_batch(owner, ["{}", "{}"])
    assert postgres_batch_store.claim_queued_batch("worker-cancel") == (batch_id, owner)
    assert postgres_batch_store.claim_next_item(
        batch_id, owner, worker_id="worker-cancel",
    ) == (1, "{}")

    cancelled = postgres_batch_store.cancel_batch(batch_id, owner)
    assert cancelled is not None
    assert cancelled["status"] == "running"
    assert cancelled["cancel_requested"] is True
    assert postgres_batch_store.batch_cancel_requested(batch_id, owner) is True

    # The current verification may finish; the worker must not claim another item.
    postgres_batch_store.record_item_result(
        batch_id, owner, 1, result_json='{"answer_verdict":"GROUNDED"}', error_code=None,
        worker_id="worker-cancel",
    )
    assert postgres_batch_store.claim_next_item(
        batch_id, owner, worker_id="worker-cancel",
    ) is None
    assert postgres_batch_store.finish_batch(batch_id, owner, worker_id="worker-cancel") == "cancelled"

    result = postgres_batch_store.get_batch(batch_id, owner)
    assert result is not None
    assert result["status"] == "cancelled"
    assert result["succeeded"] == 1
    assert result["pending"] == 1


def test_postgres_workers_atomically_claim_distinct_batches(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"
    batches = {
        postgres_batch_store.create_batch(owner, ["{}"]),
        postgres_batch_store.create_batch(owner, ["{}"]),
    }
    with ThreadPoolExecutor(max_workers=2) as workers:
        claims = list(workers.map(postgres_batch_store.claim_queued_batch, ["worker-a", "worker-b"]))

    assert all(claim is not None for claim in claims)
    claimed_ids = {claim[0] for claim in claims if claim is not None}
    assert claimed_ids == batches


def test_postgres_concurrent_idempotent_submissions_create_one_batch(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"
    key_hash = "c" * 64
    request_hash = "d" * 64

    def submit(_: int) -> str:
        return postgres_batch_store.create_batch(
            owner, ['{"answer":"same request"}'],
            idempotency_key_hash=key_hash, request_hash=request_hash,
        )

    with ThreadPoolExecutor(max_workers=8) as workers:
        batch_ids = list(workers.map(submit, range(8)))

    assert len(set(batch_ids)) == 1
    assert [batch["batch_id"] for batch in postgres_batch_store.list_batches(owner)] == [batch_ids[0]]


def test_postgres_concurrent_submissions_respect_tenant_pending_limit(postgres_batch_store):
    owner = f"tenant-{uuid4().hex}"

    def submit(ordinal: int) -> str | None:
        try:
            return postgres_batch_store.create_batch(owner, [f'{{"answer":"{ordinal}"}}'])
        except postgres_batch_store.BatchQueueFull:
            return None

    with ThreadPoolExecutor(max_workers=12) as workers:
        outcomes = list(workers.map(submit, range(12)))

    admitted = [batch_id for batch_id in outcomes if batch_id is not None]
    rejected = [batch_id for batch_id in outcomes if batch_id is None]
    assert len(admitted) == 8
    assert len(rejected) == 4
    assert len(postgres_batch_store.list_batches(owner)) == 8
