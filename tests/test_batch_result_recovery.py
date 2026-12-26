"""An interrupted persistence acknowledgement must not change a verification decision."""
import asyncio
import json

import pytest

from grounded import api, batch_jobs


@pytest.mark.parametrize("commit_before_disconnect", [False, True], ids=["before-write", "after-commit"])
def test_successful_verification_survives_interrupted_result_write(
    monkeypatch, tmp_path, commit_before_disconnect
):
    for name in ("GROUNDED_BATCH_DATABASE_URL", "GROUNDED_BATCH_WORKER_DATABASE_URL",
                 "GROUNDED_BATCH_MIGRATION_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROUNDED_BATCH_STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("GROUNDED_BATCH_WORKER_MODE", "external")
    monkeypatch.setenv("GROUNDED_BATCH_WORKER_LEASE_SECONDS", "30")
    monkeypatch.setattr(batch_jobs, "_now", lambda: "2030-01-01T00:00:00.000000Z")
    tenant = "tenant-a"
    payload = json.dumps({"policy_set": "Returns are free.", "answer": "Returns are free."})
    expected = api._verify_batch_item(payload)
    batch = batch_jobs.create_batch(tenant, [payload])
    assert batch_jobs.claim_queued_batch("first") == (batch, tenant)
    persist = batch_jobs.record_item_result
    attempts = []
    metrics = []
    monkeypatch.setattr(api, "record_batch_item_metrics", lambda a, b, outcome, t: metrics.append(outcome))

    def interrupted(*args, **kwargs):
        attempts.append(kwargs["error_code"])
        if len(attempts) == 1:
            if commit_before_disconnect:
                persist(*args, **kwargs)
            raise batch_jobs.BatchStoreError("Test: interrupted write acknowledgement")
        return persist(*args, **kwargs)

    monkeypatch.setattr(batch_jobs, "record_item_result", interrupted)
    asyncio.run(api._run_verification_batch(batch, tenant, worker_id="first", already_claimed=True))
    # Neither a second, contradictory write nor a terminal verifier metric is valid.
    assert attempts == [None]
    assert metrics == []
    assert batch_jobs.batch_items(batch, "tenant-b") is None
    assert batch_jobs.get_batch(batch, tenant)["status"] == "running"

    # Let a fresh worker reclaim the batch through the real lease lifecycle.
    monkeypatch.setattr(batch_jobs, "_now", lambda: "2030-01-01T01:01:00.000000Z")
    assert batch_jobs.claim_queued_batch("replacement") == (batch, tenant)
    asyncio.run(api._run_verification_batch(batch, tenant, worker_id="replacement", already_claimed=True))
    summary = batch_jobs.get_batch(batch, tenant)
    assert (summary["status"], summary["succeeded"], summary["failed"]) == ("succeeded", 1, 0)
    [item] = batch_jobs.batch_items(batch, tenant)
    assert (item["report"], item["error_code"]) == (expected, None)
    assert attempts == ([None] if commit_before_disconnect else [None, None])
