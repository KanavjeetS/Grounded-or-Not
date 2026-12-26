"""Run a bounded, real-process crash drill on a disposable SQLite or hosted-CI PostgreSQL store."""
from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit

FIRST, NEXT = "crash-drill-first", "crash-drill-next"
TENANT = "restart-drill"
PAYLOAD = {"answer": "Unused items are returnable for a full refund within 60 days of delivery.",
           "policy_set": "Unused items in original packaging can be returned for a full refund within 30 days of delivery.",
           "entailment_screen": True}


def expect(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def worker(batch_id, role, channel):
    from grounded import api, batch_jobs
    try:
        if role == FIRST:
            expect(batch_jobs.claim_queued_batch(role) == (batch_id, TENANT), "first claim mismatch")
            row = batch_jobs.claim_next_item(batch_id, TENANT, worker_id=role)
            expect(row is not None, "first worker got no item")
            # This observable point is AFTER durable item reservation, BEFORE result persistence.
            channel.send(("reserved", row[0]))
            channel.recv()  # parent deliberately terminates this child; no artificial lease mutation
        else:
            deadline = time.monotonic() + 65
            while time.monotonic() < deadline:
                claim = batch_jobs.claim_queued_batch(role)
                if claim:
                    expect(claim == (batch_id, TENANT), "replacement claim mismatch")
                    break
                time.sleep(0.25)
            else:
                raise TimeoutError("replacement could not reclaim before deadline")
            expect(not batch_jobs.heartbeat_batch(batch_id, TENANT, FIRST), "old owner renewed new lease")
            asyncio.run(api._run_verification_batch(batch_id, TENANT, worker_id=role, already_claimed=True))
            channel.send(("completed", None))
    finally:
        channel.close()


def run_child(ctx, batch_id, role, expected, timeout):
    receive, send = ctx.Pipe()
    p = ctx.Process(target=worker, args=(batch_id, role, send))
    p.start()
    send.close()
    try:
        expect(receive.poll(timeout), f"{role} timed out")
        status, value = receive.recv()
        expect(status == expected, f"unexpected {role} checkpoint")
        if role == FIRST:
            p.kill()
        p.join(10)
        expect(not p.is_alive(), f"{role} did not exit")
        expect(p.exitcode != 0 if role == FIRST else p.exitcode == 0, f"{role} exit did not match drill")
        return value
    finally:
        receive.close()
        if p.is_alive():
            p.kill()
            p.join(10)
        p.close()


def configure(store, tmp):
    pg = {}
    if store == "postgres-ci":
        expect(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("CI") == "true",
               "PostgreSQL mode is only for the dedicated hosted CI test service")
        for key, role in (("GROUNDED_BATCH_DATABASE_URL", "grounded_app"),
                          ("GROUNDED_BATCH_WORKER_DATABASE_URL", "grounded_worker")):
            url = os.environ.get(key, "")
            parts = urlsplit(url)
            expect(parts.scheme == "postgresql" and parts.hostname == "localhost" and parts.port == 5432
                   and parts.username == role and parts.path == "/grounded" and not parts.query and not parts.fragment,
                   "refusing anything except the dedicated local CI PostgreSQL service")
            pg[key] = url
    # Do not pick up production stores, webhooks, telemetry, redis or optional model configuration.
    for key in list(os.environ):
        if key.startswith(("GROUNDED_", "OTEL_", "PG")):
            del os.environ[key]
    os.environ.update(pg, GROUNDED_BATCH_WORKER_MODE="external", GROUNDED_BATCH_WORKER_LEASE_SECONDS="30")
    if store == "sqlite":
        os.environ["GROUNDED_BATCH_STORE_DIR"] = str(Path(tmp) / "store")


def drill(store):
    with tempfile.TemporaryDirectory(prefix="grounded-restart-drill-") as tmp:
        configure(store, tmp)
        from grounded import api, batch_jobs
        from grounded.replay import replay_report

        raw = json.dumps(PAYLOAD)
        expected = api._verify_batch_item(raw)
        batch_id = batch_jobs.create_batch(TENANT, [raw])
        ctx = multiprocessing.get_context("spawn")
        start = time.monotonic()
        run_child(ctx, batch_id, FIRST, "reserved", 20)
        expect(batch_jobs.get_batch(batch_id, TENANT)["status"] == "running", "crash did not leave an active lease")
        expect(batch_jobs.claim_queued_batch(NEXT) is None, "second process claimed before lease expiry")
        run_child(ctx, batch_id, NEXT, "completed", 80)
        final = batch_jobs.get_batch(batch_id, TENANT)
        expect((final["status"], final["succeeded"], final["failed"]) == ("succeeded", 1, 0), "invalid final state")
        [item] = batch_jobs.batch_items(batch_id, TENANT)
        expect(item["report"] == expected and item["error_code"] is None, "stored report differs from standalone")
        expect(batch_jobs.batch_items(batch_id, "other-tenant") is None, "cross-tenant report visibility")
        replay = replay_report(item["report"], {"answer": PAYLOAD["answer"], "policy": PAYLOAD["policy_set"]})
        expect(replay["matched"], "recovered report cannot replay")
        expect(batch_jobs.delete_batch(batch_id, TENANT) is True, "disposable row cleanup failed")
        return {"kind": "process-restart-after-durable-item-reservation", "store": store,
                "lease_seconds": 30, "elapsed_seconds": round(time.monotonic() - start, 2),
                "stale_owner_heartbeat_rejected": True, "pre_expiry_claim_rejected": True,
                "canonical_report_hash": replay["actual_hash"], "replay_matched": True,
                "cross_tenant_hidden": True, "succeeded": 1, "failed": 0,
                "production_or_replica_failover_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", choices=["sqlite", "postgres-ci"], default="sqlite")
    args = parser.parse_args()
    print(json.dumps(drill(args.store), indent=2))
