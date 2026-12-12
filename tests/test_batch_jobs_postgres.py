from __future__ import annotations

import os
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
