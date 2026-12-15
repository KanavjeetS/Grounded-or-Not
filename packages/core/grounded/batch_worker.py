"""External PostgreSQL-backed worker for durable verification batches."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from uuid import uuid4

from grounded import api, batch_webhooks
from grounded.batch_jobs import (
    BatchStoreError,
    claim_queued_batch,
    recover_pending_batches,
    set_webhook_tenants,
)
from grounded.telemetry import record_batch_claim_metric


logger = logging.getLogger("grounded.batch_worker")
_HEALTH_HOST = "127.0.0.1"
_HEALTH_PORT = 8091
_HEALTH_STALE_SECONDS = 15


class _WorkerHealth:
    def __init__(self) -> None:
        self.ready = False
        self.processing = False
        self.last_queue_success: float | None = None

    def is_ready(self) -> bool:
        if not self.ready:
            return False
        if self.processing:
            return True
        return (
            self.last_queue_success is not None
            and time.monotonic() - self.last_queue_success <= _HEALTH_STALE_SECONDS
        )


async def _serve_health_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    health: _WorkerHealth,
) -> None:
    try:
        request = await asyncio.wait_for(reader.readline(), timeout=1)
    except (asyncio.TimeoutError, ValueError):
        request = b""
    request_parts = request.decode("ascii", errors="replace").split()
    if (
        len(request_parts) >= 2
        and request_parts[0] == "GET"
        and request_parts[1] == "/health/live"
    ):
        status, payload = "200 OK", b'{"status":"alive"}'
    elif (
        len(request_parts) >= 2
        and request_parts[0] == "GET"
        and request_parts[1] == "/health/ready"
    ):
        is_ready = health.is_ready()
        status = "200 OK" if is_ready else "503 Service Unavailable"
        payload = b'{"status":"ready"}' if is_ready else b'{"status":"unready"}'
    elif request_parts:
        status, payload = "404 Not Found", b'{"status":"not_found"}'
    else:
        status, payload = "400 Bad Request", b'{"status":"bad_request"}'
    writer.write(
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nConnection: close\r\n"
        f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
        + payload
    )
    try:
        await writer.drain()
    except ConnectionError:
        pass
    writer.close()
    try:
        await writer.wait_closed()
    except ConnectionError:
        pass


async def run() -> None:
    if not os.environ.get("GROUNDED_BATCH_DATABASE_URL", "").strip():
        raise RuntimeError(
            "The external batch worker requires GROUNDED_BATCH_DATABASE_URL."
        )
    if not os.environ.get("GROUNDED_BATCH_WORKER_DATABASE_URL", "").strip():
        raise RuntimeError(
            "The external batch worker requires GROUNDED_BATCH_WORKER_DATABASE_URL."
        )

    health = _WorkerHealth()
    health_server = await asyncio.start_server(
        lambda reader, writer: _serve_health_request(reader, writer, health),
        _HEALTH_HOST,
        _HEALTH_PORT,
        limit=1024,
    )
    maintenance: list[asyncio.Task[None]] = []
    try:
        api._BATCH_WEBHOOK_TARGETS = await asyncio.to_thread(
            batch_webhooks.load_targets
        )
        set_webhook_tenants(set(api._BATCH_WEBHOOK_TARGETS))
        await asyncio.to_thread(recover_pending_batches)
        if api._BATCH_WEBHOOK_TARGETS:
            maintenance.append(
                asyncio.create_task(
                    api._batch_webhook_loop(), name="grounded-batch-webhooks"
                )
            )
        maintenance.append(
            asyncio.create_task(
                api._batch_retention_loop(), name="grounded-batch-retention"
            )
        )
        worker_id = uuid4().hex
        while True:
            try:
                claimed = await asyncio.to_thread(claim_queued_batch, worker_id)
            except BatchStoreError as error:
                health.ready = False
                health.last_queue_success = None
                record_batch_claim_metric(
                    getattr(api.app.state, "grounded_batch_claim_counter", None),
                    "error",
                )
                logger.error(
                    "Could not claim a durable batch (%s).", type(error).__name__
                )
                await asyncio.sleep(5)
                continue
            health.last_queue_success = time.monotonic()
            health.ready = True
            if claimed is None:
                record_batch_claim_metric(
                    getattr(api.app.state, "grounded_batch_claim_counter", None),
                    "empty",
                )
                await asyncio.sleep(1)
                continue
            record_batch_claim_metric(
                getattr(api.app.state, "grounded_batch_claim_counter", None), "claimed"
            )
            batch_id, tenant_id = claimed
            health.processing = True
            try:
                await api._run_verification_batch(
                    batch_id,
                    tenant_id,
                    worker_id=worker_id,
                    already_claimed=True,
                )
            finally:
                health.processing = False
    finally:
        health.ready = False
        health_server.close()
        await health_server.wait_closed()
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
