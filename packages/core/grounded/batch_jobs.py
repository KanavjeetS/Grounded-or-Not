"""Tenant-scoped durable storage for bounded verification batches."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, cast
from uuid import uuid4

from filelock import FileLock, Timeout as FileLockTimeout


_TENANT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_BATCH_ID = re.compile(r"[0-9a-f]{32}\Z")
_WEBHOOK_TENANTS: frozenset[str] = frozenset()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS verification_batches (
    batch_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'succeeded', 'completed_with_errors', 'cancelled')),
    total INTEGER NOT NULL CHECK(total > 0),
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    idempotency_key_hash TEXT,
    request_hash TEXT,
    worker_id TEXT,
    lease_expires_at TEXT
);
CREATE INDEX IF NOT EXISTS verification_batches_tenant_created
    ON verification_batches(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS verification_batches_completed
    ON verification_batches(completed_at);
CREATE TABLE IF NOT EXISTS verification_batch_items (
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES verification_batches(batch_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK(ordinal > 0),
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'succeeded', 'failed')),
    request_json TEXT NOT NULL,
    result_json TEXT,
    error_code TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(batch_id, ordinal)
);
CREATE TABLE IF NOT EXISTS verification_batch_webhook_events (
    event_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL,
    locked_until TEXT,
    delivered_at TEXT,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(batch_id, event_type)
);
CREATE INDEX IF NOT EXISTS verification_batch_webhooks_due
    ON verification_batch_webhook_events(delivered_at, next_attempt_at, locked_until);
"""


class BatchStoreError(RuntimeError):
    """The durable batch store is missing or unsafe to use."""


class BatchQueueFull(RuntimeError):
    """The tenant has reached the configured pending-batch limit."""


class BatchIdempotencyConflict(RuntimeError):
    """An idempotency key was already used for a different batch payload."""


_MAX_PENDING_BATCHES_PER_TENANT = 8
_MAX_PENDING_BATCHES_GLOBAL = 128
_MAX_RETAINED_BATCHES_PER_TENANT = 500


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def set_webhook_tenants(tenant_ids: set[str]) -> None:
    """Enable completion events only for tenants with configured destinations."""
    global _WEBHOOK_TENANTS
    for tenant_id in tenant_ids:
        _validate_owner(tenant_id)
    _WEBHOOK_TENANTS = frozenset(tenant_ids)


def _enqueue_webhook(connection: sqlite3.Connection, batch_id: str, tenant_id: str,
                     status: str, completed_at: str) -> None:
    if tenant_id not in _WEBHOOK_TENANTS:
        return
    counts = connection.execute(
        "SELECT status, COUNT(*) AS count FROM verification_batch_items WHERE batch_id = ? GROUP BY status",
        (batch_id,),
    ).fetchall()
    progress = {str(row["status"]): int(row["count"]) for row in counts}
    event_id = uuid4().hex
    event_type = "batch.completed"
    payload = {
        "event_id": event_id,
        "event_type": event_type,
        "tenant_id": tenant_id,
        "batch_id": batch_id,
        "status": status,
        "total": sum(progress.values()),
        "succeeded": progress.get("succeeded", 0),
        "failed": progress.get("failed", 0),
        "completed_at": completed_at,
    }
    connection.execute(
        "INSERT OR IGNORE INTO verification_batch_webhook_events "
        "(event_id, batch_id, tenant_id, event_type, payload_json, next_attempt_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (event_id, batch_id, tenant_id, event_type, json.dumps(payload, separators=(",", ":")),
         completed_at, completed_at),
    )


def claim_webhook_event() -> dict[str, Any] | None:
    """Claim one due outbox event with a short lease for crash recovery."""
    connection = _connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        now = datetime.now(UTC)
        now_text = now.isoformat(timespec="microseconds").replace("+00:00", "Z")
        row = connection.execute(
            "SELECT event_id, tenant_id, event_type, payload_json, attempts "
            "FROM verification_batch_webhook_events WHERE delivered_at IS NULL "
            "AND next_attempt_at <= ? AND (locked_until IS NULL OR locked_until <= ?) "
            "ORDER BY next_attempt_at, created_at LIMIT 1",
            (now_text, now_text),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        lease = (now + timedelta(seconds=30)).isoformat(timespec="microseconds").replace("+00:00", "Z")
        connection.execute(
            "UPDATE verification_batch_webhook_events SET locked_until = ? WHERE event_id = ?",
            (lease, row["event_id"]),
        )
        connection.commit()
        return {key: row[key] for key in ("event_id", "tenant_id", "event_type", "payload_json", "attempts")}
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("A batch webhook event could not be claimed.") from error
    finally:
        connection.close()


def finish_webhook_event(event_id: str, *, error_code: str | None) -> None:
    """Record delivery and schedule bounded retry after a safe failure code."""
    connection = _connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT attempts FROM verification_batch_webhook_events WHERE event_id = ? AND delivered_at IS NULL",
            (event_id,),
        ).fetchone()
        if row is None:
            connection.commit()
            return
        timestamp = datetime.now(UTC)
        if error_code is None:
            connection.execute(
                "UPDATE verification_batch_webhook_events SET delivered_at = ?, locked_until = NULL, "
                "last_error_code = NULL WHERE event_id = ?",
                (timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z"), event_id),
            )
        else:
            attempts = int(row["attempts"]) + 1
            next_attempt = timestamp + timedelta(seconds=min(2 ** min(attempts, 12), 3600))
            connection.execute(
                "UPDATE verification_batch_webhook_events SET attempts = ?, next_attempt_at = ?, "
                "locked_until = NULL, last_error_code = ? WHERE event_id = ?",
                (attempts, next_attempt.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                 error_code, event_id),
            )
        connection.commit()
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("A batch webhook delivery result could not be saved.") from error
    finally:
        connection.close()


def _database_path() -> Path:
    configured = os.environ.get("GROUNDED_BATCH_STORE_DIR", "").strip()
    if not configured:
        raise BatchStoreError("Durable batch processing is not configured.")
    base = Path(configured).expanduser()
    if not base.is_absolute() or base.is_symlink():
        raise BatchStoreError("GROUNDED_BATCH_STORE_DIR must be an absolute, non-symlink directory.")
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        resolved_base = base.resolve(strict=True)
        if os.name != "nt":
            os.chmod(resolved_base, 0o700)
    except OSError as error:
        raise BatchStoreError("The durable batch store is unavailable.") from error
    if not resolved_base.is_dir():
        raise BatchStoreError("GROUNDED_BATCH_STORE_DIR must name a directory.")
    database = resolved_base / "verification-batches.sqlite3"
    if database.is_symlink():
        raise BatchStoreError("The durable batch database must not be a symbolic link.")
    return database


def retention_days() -> int:
    raw = os.environ.get("GROUNDED_BATCH_RETENTION_DAYS", "14").strip()
    try:
        days = int(raw)
    except ValueError as error:
        raise BatchStoreError("GROUNDED_BATCH_RETENTION_DAYS must be between 1 and 365.") from error
    if not 1 <= days <= 365:
        raise BatchStoreError("GROUNDED_BATCH_RETENTION_DAYS must be between 1 and 365.")
    return days


def worker_lease_seconds() -> int:
    raw = os.environ.get("GROUNDED_BATCH_WORKER_LEASE_SECONDS", "120").strip()
    try:
        seconds = int(raw)
    except ValueError as error:
        raise BatchStoreError("GROUNDED_BATCH_WORKER_LEASE_SECONDS must be between 30 and 3600.") from error
    if not 30 <= seconds <= 3600:
        raise BatchStoreError("GROUNDED_BATCH_WORKER_LEASE_SECONDS must be between 30 and 3600.")
    return seconds


def _validate_worker_id(worker_id: str) -> None:
    if not isinstance(worker_id, str) or not _TENANT_ID.fullmatch(worker_id):
        raise ValueError("A valid batch worker identity is required.")


def _lease_expiry(timestamp: str | None = None) -> str:
    now = datetime.now(UTC) if timestamp is None else datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return (now + timedelta(seconds=worker_lease_seconds())).isoformat(timespec="microseconds").replace(
        "+00:00", "Z",
    )


def _connect(tenant_id: str | None = None) -> sqlite3.Connection:
    if os.environ.get("GROUNDED_BATCH_DATABASE_URL", "").strip():
        try:
            from grounded.batch_postgres import connect

            return cast(sqlite3.Connection, connect(tenant_id))
        except (ImportError, RuntimeError) as error:
            raise BatchStoreError("The PostgreSQL batch store could not be opened.") from error
    database = _database_path()
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(database, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        with FileLock(str(database.with_name(".verification-batches.init.lock")), timeout=30):
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA secure_delete = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            try:
                columns = {
                    str(row["name"]) for row in connection.execute("PRAGMA table_info(verification_batches)")
                }
                if "idempotency_key_hash" not in columns:
                    connection.execute("ALTER TABLE verification_batches ADD COLUMN idempotency_key_hash TEXT")
                if "request_hash" not in columns:
                    connection.execute("ALTER TABLE verification_batches ADD COLUMN request_hash TEXT")
                if "worker_id" not in columns:
                    connection.execute("ALTER TABLE verification_batches ADD COLUMN worker_id TEXT")
                if "lease_expires_at" not in columns:
                    connection.execute("ALTER TABLE verification_batches ADD COLUMN lease_expires_at TEXT")
                item_columns = {
                    str(row["name"]) for row in connection.execute("PRAGMA table_info(verification_batch_items)")
                }
                if "tenant_id" not in item_columns:
                    connection.execute("ALTER TABLE verification_batch_items ADD COLUMN tenant_id TEXT")
                    connection.execute(
                        "UPDATE verification_batch_items SET tenant_id = ("
                        "SELECT tenant_id FROM verification_batches "
                        "WHERE verification_batches.batch_id = verification_batch_items.batch_id)",
                    )
                connection.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS verification_batches_idempotency "
                    "ON verification_batches(tenant_id, idempotency_key_hash) WHERE idempotency_key_hash IS NOT NULL",
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS verification_batches_lease "
                    "ON verification_batches(status, lease_expires_at)",
                )
                connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise
        if os.name != "nt":
            os.chmod(database, 0o600)
        return connection
    except (FileLockTimeout, OSError, sqlite3.Error) as error:
        if connection is not None:
            connection.close()
        raise BatchStoreError("The durable batch store could not be opened.") from error


def _purge_expired(connection: sqlite3.Connection, days: int) -> int:
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="microseconds").replace(
        "+00:00", "Z",
    )
    cursor = connection.execute(
        "DELETE FROM verification_batches WHERE completed_at IS NOT NULL AND completed_at < ?",
        (cutoff,),
    )
    removed = max(cursor.rowcount, 0)
    events = connection.execute(
        "DELETE FROM verification_batch_webhook_events WHERE delivered_at IS NOT NULL AND created_at < ?",
        (cutoff,),
    )
    return removed + max(events.rowcount, 0)


def _reclaim_deleted_storage(connection: sqlite3.Connection) -> None:
    try:
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint is not None and checkpoint[0] == 0:
            connection.execute("VACUUM")
    except sqlite3.Error:
        # Logical deletion has committed; a later retention sweep can retry compaction.
        return


def purge_expired_batches() -> None:
    connection = _connect()
    try:
        if _purge_expired(connection, retention_days()) > 0:
            _reclaim_deleted_storage(connection)
    finally:
        connection.close()


def _recover_expired_leases(connection: sqlite3.Connection, timestamp: str) -> None:
    expired = "status = 'running' AND (lease_expires_at IS NULL OR lease_expires_at <= ?)"
    connection.execute(
        "UPDATE verification_batch_items SET status = 'queued', updated_at = ? "
        "WHERE status = 'running' AND batch_id IN "
        f"(SELECT batch_id FROM verification_batches WHERE {expired})",
        (timestamp, timestamp),
    )
    connection.execute(
        "UPDATE verification_batches SET status = 'queued', updated_at = ?, worker_id = NULL, "
        "lease_expires_at = NULL WHERE " + expired + " AND cancel_requested = 0",
        (timestamp, timestamp),
    )
    cancelled = connection.execute(
        "SELECT batch_id, tenant_id FROM verification_batches WHERE " + expired + " AND cancel_requested = 1",
        (timestamp,),
    ).fetchall()
    connection.execute(
        "UPDATE verification_batches SET status = 'cancelled', updated_at = ?, completed_at = ?, "
        "worker_id = NULL, lease_expires_at = NULL WHERE " + expired + " AND cancel_requested = 1",
        (timestamp, timestamp, timestamp),
    )
    for row in cancelled:
        _enqueue_webhook(connection, str(row["batch_id"]), str(row["tenant_id"]), "cancelled", timestamp)


def _validate_owner(tenant_id: str) -> None:
    if not isinstance(tenant_id, str) or not _TENANT_ID.fullmatch(tenant_id):
        raise ValueError("A valid tenant identity is required for batch operations.")


def _validate_batch_id(batch_id: str) -> None:
    if not isinstance(batch_id, str) or not _BATCH_ID.fullmatch(batch_id):
        raise ValueError("The batch ID is invalid.")


def create_batch(
    tenant_id: str,
    requests: list[str],
    *,
    idempotency_key_hash: str | None = None,
    request_hash: str | None = None,
) -> str:
    _validate_owner(tenant_id)
    if not requests:
        raise ValueError("A verification batch must contain at least one item.")
    if len(requests) > 500:
        raise ValueError("A verification batch may contain at most 500 items.")
    if (idempotency_key_hash is None) != (request_hash is None):
        raise ValueError("Batch idempotency requires both key and request hashes.")
    if idempotency_key_hash is not None and (
        not re.fullmatch(r"[0-9a-f]{64}", idempotency_key_hash)
        or request_hash is None
        or not re.fullmatch(r"[0-9a-f]{64}", request_hash)
    ):
        raise ValueError("Batch idempotency hashes must be lowercase SHA-256 digests.")
    batch_id = uuid4().hex
    timestamp = _now()
    connection = _connect(tenant_id)
    try:
        if _purge_expired(connection, retention_days()) > 0:
            _reclaim_deleted_storage(connection)
        connection.execute("BEGIN IMMEDIATE")
        if idempotency_key_hash is not None:
            existing = connection.execute(
                "SELECT batch_id, request_hash FROM verification_batches "
                "WHERE tenant_id = ? AND idempotency_key_hash = ?",
                (tenant_id, idempotency_key_hash),
            ).fetchone()
            if existing is not None:
                connection.commit()
                if existing["request_hash"] != request_hash:
                    raise BatchIdempotencyConflict(
                        "Idempotency-Key was already used with a different verification batch."
                    )
                return str(existing["batch_id"])
        pending_for_tenant = connection.execute(
            "SELECT COUNT(*) FROM verification_batches WHERE tenant_id = ? AND status IN ('queued', 'running')",
            (tenant_id,),
        ).fetchone()[0]
        if pending_for_tenant >= _MAX_PENDING_BATCHES_PER_TENANT:
            connection.rollback()
            raise BatchQueueFull("This tenant already has eight queued or running batches.")
        pending_global = connection.execute(
            "SELECT COUNT(*) FROM verification_batches WHERE status IN ('queued', 'running')",
        ).fetchone()[0]
        if pending_global >= _MAX_PENDING_BATCHES_GLOBAL:
            connection.rollback()
            raise BatchQueueFull("The durable batch queue is at capacity.")
        retained_for_tenant = connection.execute(
            "SELECT COUNT(*) FROM verification_batches WHERE tenant_id = ?",
            (tenant_id,),
        ).fetchone()[0]
        if retained_for_tenant >= _MAX_RETAINED_BATCHES_PER_TENANT:
            connection.rollback()
            raise BatchQueueFull("This tenant has reached its retained batch limit; delete completed batches to continue.")
        connection.execute(
            "INSERT INTO verification_batches(batch_id, tenant_id, status, total, created_at, updated_at, "
            "idempotency_key_hash, request_hash) VALUES (?, ?, 'queued', ?, ?, ?, ?, ?)",
            (batch_id, tenant_id, len(requests), timestamp, timestamp, idempotency_key_hash, request_hash),
        )
        connection.executemany(
            "INSERT INTO verification_batch_items(tenant_id, batch_id, ordinal, status, request_json, updated_at) "
            "VALUES (?, ?, ?, 'queued', ?, ?)",
            [(tenant_id, batch_id, index, value, timestamp) for index, value in enumerate(requests, start=1)],
        )
        connection.commit()
        return batch_id
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("The batch could not be saved durably.") from error
    finally:
        connection.close()


def recover_pending_batches() -> list[tuple[str, str]]:
    purge_expired_batches()
    connection = _connect()
    try:
        timestamp = _now()
        connection.execute("BEGIN IMMEDIATE")
        _recover_expired_leases(connection, timestamp)
        rows = connection.execute(
            "SELECT batch_id, tenant_id FROM verification_batches WHERE status = 'queued' ORDER BY created_at",
        ).fetchall()
        connection.commit()
        return [(str(row["batch_id"]), str(row["tenant_id"])) for row in rows]
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("Pending batches could not be recovered.") from error
    finally:
        connection.close()


def claim_queued_batch(worker_id: str) -> tuple[str, str] | None:
    """Atomically reserve one queued batch for a worker with an expiring lease."""
    _validate_worker_id(worker_id)
    connection = _connect()
    try:
        timestamp = _now()
        lease = _lease_expiry(timestamp)
        connection.execute("BEGIN IMMEDIATE")
        _recover_expired_leases(connection, timestamp)
        row = connection.execute(
            "SELECT batch_id, tenant_id FROM verification_batches "
            "WHERE status = 'queued' AND cancel_requested = 0 ORDER BY created_at LIMIT 1",
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        cursor = connection.execute(
            "UPDATE verification_batches SET status = 'running', worker_id = ?, lease_expires_at = ?, "
            "updated_at = ? WHERE batch_id = ? AND tenant_id = ? AND status = 'queued'",
            (worker_id, lease, timestamp, row["batch_id"], row["tenant_id"]),
        )
        connection.commit()
        if cursor.rowcount != 1:
            return None
        return str(row["batch_id"]), str(row["tenant_id"])
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("A queued batch could not be reserved.") from error
    finally:
        connection.close()


def claim_next_item(
    batch_id: str, tenant_id: str, *, worker_id: str = "legacy-inline",
) -> tuple[int, str] | None:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    _validate_worker_id(worker_id)
    connection = _connect(tenant_id)
    try:
        connection.execute("BEGIN IMMEDIATE")
        batch = connection.execute(
            "SELECT status, cancel_requested, worker_id FROM verification_batches "
            "WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if (batch is None or batch["status"] != "running" or batch["cancel_requested"]
                or batch["worker_id"] != worker_id):
            connection.commit()
            return None
        item = connection.execute(
            "SELECT ordinal, request_json FROM verification_batch_items "
            "WHERE batch_id = ? AND status = 'queued' ORDER BY ordinal LIMIT 1",
            (batch_id,),
        ).fetchone()
        if item is None:
            connection.commit()
            return None
        timestamp = _now()
        connection.execute(
            "UPDATE verification_batch_items SET status = 'running', updated_at = ? "
            "WHERE batch_id = ? AND tenant_id = ? AND ordinal = ?",
            (timestamp, batch_id, tenant_id, item["ordinal"]),
        )
        connection.execute(
            "UPDATE verification_batches SET updated_at = ?, lease_expires_at = ? "
            "WHERE batch_id = ? AND tenant_id = ? AND worker_id = ?",
            (timestamp, _lease_expiry(timestamp), batch_id, tenant_id, worker_id),
        )
        connection.commit()
        return int(item["ordinal"]), str(item["request_json"])
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("The next batch item could not be claimed.") from error
    finally:
        connection.close()


def start_batch(batch_id: str, tenant_id: str, *, worker_id: str = "legacy-inline") -> bool:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    _validate_worker_id(worker_id)
    connection = _connect(tenant_id)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT status, cancel_requested FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if row is None or row["status"] != "queued":
            connection.commit()
            return False
        timestamp = _now()
        if row["cancel_requested"]:
            connection.execute(
                "UPDATE verification_batches SET status = 'cancelled', updated_at = ?, completed_at = ? "
                "worker_id = NULL, lease_expires_at = NULL WHERE batch_id = ? AND tenant_id = ?",
                (timestamp, timestamp, batch_id, tenant_id),
            )
            _enqueue_webhook(connection, batch_id, tenant_id, "cancelled", timestamp)
            connection.commit()
            return False
        cursor = connection.execute(
            "UPDATE verification_batches SET status = 'running', updated_at = ?, worker_id = ?, "
            "lease_expires_at = ? "
            "WHERE batch_id = ? AND tenant_id = ? AND status = 'queued'",
            (timestamp, worker_id, _lease_expiry(timestamp), batch_id, tenant_id),
        )
        connection.commit()
        return cursor.rowcount == 1
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("The batch could not be started.") from error
    finally:
        connection.close()


def heartbeat_batch(batch_id: str, tenant_id: str, worker_id: str) -> bool:
    """Extend a live batch lease only when the caller still owns it."""
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    _validate_worker_id(worker_id)
    connection = _connect(tenant_id)
    try:
        timestamp = _now()
        cursor = connection.execute(
            "UPDATE verification_batches SET lease_expires_at = ?, updated_at = ? "
            "WHERE batch_id = ? AND tenant_id = ? AND status = 'running' AND worker_id = ?",
            (_lease_expiry(timestamp), timestamp, batch_id, tenant_id, worker_id),
        )
        return cursor.rowcount == 1
    except sqlite3.Error as error:
        raise BatchStoreError("The batch worker lease could not be renewed.") from error
    finally:
        connection.close()


def batch_cancel_requested(batch_id: str, tenant_id: str) -> bool:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    connection = _connect(tenant_id)
    try:
        row = connection.execute(
            "SELECT cancel_requested FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        return row is None or bool(row["cancel_requested"])
    except sqlite3.Error as error:
        raise BatchStoreError("The batch cancellation state could not be read.") from error
    finally:
        connection.close()


def record_item_result(
    batch_id: str,
    tenant_id: str,
    ordinal: int,
    *,
    result_json: str | None,
    error_code: str | None,
    worker_id: str = "legacy-inline",
) -> None:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    _validate_worker_id(worker_id)
    status = "succeeded" if result_json is not None else "failed"
    connection = _connect(tenant_id)
    try:
        cursor = connection.execute(
            "UPDATE verification_batch_items SET status = ?, result_json = ?, error_code = ?, updated_at = ? "
            "WHERE batch_id = ? AND ordinal = ? AND status = 'running' "
            "AND tenant_id = ? AND EXISTS (SELECT 1 FROM verification_batches "
            "WHERE verification_batches.batch_id = verification_batch_items.batch_id "
            "AND verification_batches.tenant_id = ? AND verification_batches.status = 'running' "
            "AND verification_batches.worker_id = ?)",
            (status, result_json, error_code, _now(), batch_id, ordinal, tenant_id, tenant_id, worker_id),
        )
        if cursor.rowcount == 0:
            raise BatchStoreError("The batch item state changed before its result was recorded.")
    except sqlite3.Error as error:
        raise BatchStoreError("The batch item result could not be saved.") from error
    finally:
        connection.close()


def finish_batch(batch_id: str, tenant_id: str, *, worker_id: str = "legacy-inline") -> str:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    _validate_worker_id(worker_id)
    connection = _connect(tenant_id)
    try:
        connection.execute("BEGIN IMMEDIATE")
        batch = connection.execute(
            "SELECT status, cancel_requested, worker_id FROM verification_batches "
            "WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if batch is None:
            raise BatchStoreError("The batch disappeared before it could be finalized.")
        if batch["worker_id"] != worker_id:
            raise BatchStoreError("The batch worker lease was lost before finalization.")
        if batch["cancel_requested"]:
            status = "cancelled"
        else:
            failed = connection.execute(
                "SELECT COUNT(*) FROM verification_batch_items WHERE batch_id = ? AND status = 'failed'",
                (batch_id,),
            ).fetchone()[0]
            pending = connection.execute(
                "SELECT COUNT(*) FROM verification_batch_items WHERE batch_id = ? AND status IN ('queued', 'running')",
                (batch_id,),
            ).fetchone()[0]
            status = "completed_with_errors" if failed else "succeeded"
            if pending:
                status = "queued"
        timestamp = _now()
        completed_at = timestamp if status in {"cancelled", "succeeded", "completed_with_errors"} else None
        connection.execute(
            "UPDATE verification_batches SET status = ?, updated_at = ?, completed_at = ?, "
            "worker_id = NULL, lease_expires_at = NULL "
            "WHERE batch_id = ? AND tenant_id = ?",
            (status, timestamp, completed_at, batch_id, tenant_id),
        )
        if completed_at is not None:
            _enqueue_webhook(connection, batch_id, tenant_id, status, completed_at)
        connection.commit()
        return status
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("The batch could not be finalized.") from error
    finally:
        connection.close()


def delete_batch(batch_id: str, tenant_id: str) -> bool | None:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    connection = _connect(tenant_id)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT status FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        if row["status"] in {"queued", "running"}:
            connection.rollback()
            return False
        connection.execute(
            "DELETE FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        )
        connection.commit()
        _reclaim_deleted_storage(connection)
        return True
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("The batch could not be deleted.") from error
    finally:
        connection.close()


def cancel_batch(batch_id: str, tenant_id: str) -> dict[str, Any] | None:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    connection = _connect(tenant_id)
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT status FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        status = str(row["status"])
        timestamp = _now()
        if status == "queued":
            status = "cancelled"
            connection.execute(
                "UPDATE verification_batches SET status = 'cancelled', cancel_requested = 1, "
                "updated_at = ?, completed_at = ? WHERE batch_id = ? AND tenant_id = ?",
                (timestamp, timestamp, batch_id, tenant_id),
            )
            _enqueue_webhook(connection, batch_id, tenant_id, status, timestamp)
        elif status == "running":
            connection.execute(
                "UPDATE verification_batches SET cancel_requested = 1, updated_at = ? "
                "WHERE batch_id = ? AND tenant_id = ?",
                (timestamp, batch_id, tenant_id),
            )
        connection.commit()
        return get_batch(batch_id, tenant_id)
    except sqlite3.Error as error:
        connection.rollback()
        raise BatchStoreError("The batch could not be cancelled.") from error
    finally:
        connection.close()


def get_batch(batch_id: str, tenant_id: str) -> dict[str, Any] | None:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    connection = _connect(tenant_id)
    try:
        row = connection.execute(
            "SELECT batch_id, status, total, cancel_requested, created_at, updated_at, completed_at "
            "FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if row is None:
            return None
        counts = connection.execute(
            "SELECT status, COUNT(*) AS count FROM verification_batch_items WHERE batch_id = ? GROUP BY status",
            (batch_id,),
        ).fetchall()
        progress = {str(item["status"]): int(item["count"]) for item in counts}
        webhook = connection.execute(
            "SELECT attempts, next_attempt_at, delivered_at, last_error_code "
            "FROM verification_batch_webhook_events WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        return {
            "batch_id": str(row["batch_id"]), "status": str(row["status"]), "total": int(row["total"]),
            "succeeded": progress.get("succeeded", 0), "failed": progress.get("failed", 0),
            "pending": progress.get("queued", 0), "running": progress.get("running", 0),
            "cancel_requested": bool(row["cancel_requested"]), "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]), "completed_at": row["completed_at"],
            "webhook_delivery": None if webhook is None else {
                "status": "delivered" if webhook["delivered_at"] is not None else "pending",
                "attempts": int(webhook["attempts"]), "delivered_at": webhook["delivered_at"],
                "next_attempt_at": webhook["next_attempt_at"], "last_error_code": webhook["last_error_code"],
            },
        }
    except sqlite3.Error as error:
        raise BatchStoreError("The batch status could not be read.") from error
    finally:
        connection.close()


def list_batches(tenant_id: str, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    _validate_owner(tenant_id)
    connection = _connect(tenant_id)
    try:
        rows = connection.execute(
            "SELECT batch_id FROM verification_batches WHERE tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (tenant_id, limit, offset),
        ).fetchall()
        return [summary for row in rows if (summary := get_batch(str(row["batch_id"]), tenant_id)) is not None]
    except sqlite3.Error as error:
        raise BatchStoreError("The batch list could not be read.") from error
    finally:
        connection.close()


def batch_items(batch_id: str, tenant_id: str, *, limit: int = 20, offset: int = 0) -> list[dict[str, Any]] | None:
    _validate_batch_id(batch_id)
    _validate_owner(tenant_id)
    connection = _connect(tenant_id)
    try:
        exists = connection.execute(
            "SELECT 1 FROM verification_batches WHERE batch_id = ? AND tenant_id = ?",
            (batch_id, tenant_id),
        ).fetchone()
        if exists is None:
            return None
        rows = connection.execute(
            "SELECT ordinal, status, result_json, error_code, updated_at FROM verification_batch_items "
            "WHERE batch_id = ? ORDER BY ordinal LIMIT ? OFFSET ?",
            (batch_id, limit, offset),
        ).fetchall()
        return [
            {
                "ordinal": int(row["ordinal"]), "status": str(row["status"]),
                "report": load_json_text(row["result_json"]) if row["result_json"] is not None else None,
                "error_code": row["error_code"], "updated_at": str(row["updated_at"]),
            }
            for row in rows
        ]
    except sqlite3.Error as error:
        raise BatchStoreError("The batch results could not be read.") from error
    finally:
        connection.close()


def load_json_text(value: str) -> Any:
    import json

    return json.loads(value)
