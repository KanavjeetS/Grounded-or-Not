"""External PostgreSQL-backed worker for durable verification batches."""

from __future__ import annotations

import asyncio
import logging
import os
from uuid import uuid4

from grounded import api, batch_webhooks
from grounded.batch_jobs import BatchStoreError, claim_queued_batch, recover_pending_batches, set_webhook_tenants
from grounded.telemetry import record_batch_claim_metric


logger = logging.getLogger("grounded.batch_worker")


async def run() -> None:
    if not os.environ.get("GROUNDED_BATCH_DATABASE_URL", "").strip():
        raise RuntimeError("The external batch worker requires GROUNDED_BATCH_DATABASE_URL.")
    if not os.environ.get("GROUNDED_BATCH_WORKER_DATABASE_URL", "").strip():
        raise RuntimeError("The external batch worker requires GROUNDED_BATCH_WORKER_DATABASE_URL.")

    api._BATCH_WEBHOOK_TARGETS = await asyncio.to_thread(batch_webhooks.load_targets)
    set_webhook_tenants(set(api._BATCH_WEBHOOK_TARGETS))
    await asyncio.to_thread(recover_pending_batches)

    maintenance: list[asyncio.Task[None]] = []
    if api._BATCH_WEBHOOK_TARGETS:
        maintenance.append(asyncio.create_task(api._batch_webhook_loop(), name="grounded-batch-webhooks"))
    maintenance.append(asyncio.create_task(api._batch_retention_loop(), name="grounded-batch-retention"))
    worker_id = uuid4().hex
    try:
        while True:
            try:
                claimed = await asyncio.to_thread(claim_queued_batch, worker_id)
            except BatchStoreError as error:
                record_batch_claim_metric(getattr(api.app.state, "grounded_batch_claim_counter", None), "error")
                logger.error("Could not claim a durable batch (%s).", type(error).__name__)
                await asyncio.sleep(5)
                continue
            if claimed is None:
                record_batch_claim_metric(getattr(api.app.state, "grounded_batch_claim_counter", None), "empty")
                await asyncio.sleep(1)
                continue
            record_batch_claim_metric(getattr(api.app.state, "grounded_batch_claim_counter", None), "claimed")
            batch_id, tenant_id = claimed
            await api._run_verification_batch(
                batch_id, tenant_id, worker_id=worker_id, already_claimed=True,
            )
    finally:
        for task in maintenance:
            task.cancel()
        if maintenance:
            await asyncio.gather(*maintenance, return_exceptions=True)
        for provider_name in ("grounded_trace_provider", "grounded_metric_provider"):
            provider = getattr(api.app.state, provider_name, None)
            if provider is not None:
                await asyncio.to_thread(provider.shutdown)


def main() -> None:
    """Run one worker process; add replicas to increase batch throughput."""
    logging.basicConfig(level=os.environ.get("GROUNDED_LOG_LEVEL", "INFO"))
    asyncio.run(run())
