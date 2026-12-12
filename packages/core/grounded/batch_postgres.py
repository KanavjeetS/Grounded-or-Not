"""PostgreSQL adapter and tenant row-security schema for durable batches."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import argparse
import os
import re
import sqlite3
import threading
from typing import Any


_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False
_BATCH_ADVISORY_LOCK = 681204771


class _Row(dict[str, Any]):
    """Mapping row that keeps SQLite's string and positional indexing behavior."""

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def _row_factory(cursor: Any) -> Any:
    names = [] if cursor.description is None else [column.name for column in cursor.description]

    def make_row(values: Sequence[Any]) -> _Row:
        return _Row(zip(names, values, strict=True))

    return make_row


def _database_error(error: Exception) -> sqlite3.OperationalError:
    return sqlite3.OperationalError("The PostgreSQL batch store operation failed.")


class PostgresConnection:
    """Small DB-API adapter for the SQLite-compatible batch query surface."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def execute(self, statement: str, parameters: Sequence[Any] = ()) -> Any:
        try:
            sql = statement.strip()
            if sql.upper() == "BEGIN IMMEDIATE":
                self._connection.execute("BEGIN")
                self._connection.execute("SELECT pg_advisory_xact_lock(%s)", (_BATCH_ADVISORY_LOCK,))
                return self._connection.execute("SELECT 1")
            if sql.upper().startswith("INSERT OR IGNORE INTO "):
                sql = re.sub(r"^INSERT OR IGNORE INTO", "INSERT INTO", sql, flags=re.IGNORECASE)
                sql += " ON CONFLICT DO NOTHING"
            return self._connection.execute(sql.replace("?", "%s"), parameters)
        except Exception as error:
            if error.__class__.__module__.startswith("psycopg"):
                raise _database_error(error) from error
            raise

    def executemany(self, statement: str, parameters: Iterable[Sequence[Any]]) -> Any:
        try:
            with self._connection.cursor() as cursor:
                cursor.executemany(statement.replace("?", "%s"), parameters)
            return None
        except Exception as error:
            if error.__class__.__module__.startswith("psycopg"):
                raise _database_error(error) from error
            raise

    def commit(self) -> None:
        try:
            self._connection.commit()
        except Exception as error:
            if error.__class__.__module__.startswith("psycopg"):
                raise _database_error(error) from error
            raise

    def rollback(self) -> None:
        try:
            self._connection.rollback()
        except Exception as error:
            if error.__class__.__module__.startswith("psycopg"):
                raise _database_error(error) from error
            raise

    def close(self) -> None:
        self._connection.close()


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS verification_batches (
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
        lease_expires_at TEXT,
        UNIQUE(tenant_id, batch_id)
    )""",
    """CREATE TABLE IF NOT EXISTS verification_batch_items (
        tenant_id TEXT NOT NULL,
        batch_id TEXT NOT NULL,
        ordinal INTEGER NOT NULL CHECK(ordinal > 0),
        status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'succeeded', 'failed')),
        request_json TEXT NOT NULL,
        result_json TEXT,
        error_code TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(batch_id, ordinal),
        FOREIGN KEY(tenant_id, batch_id) REFERENCES verification_batches(tenant_id, batch_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS verification_batch_webhook_events (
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
        UNIQUE(batch_id, event_type),
        FOREIGN KEY(tenant_id, batch_id) REFERENCES verification_batches(tenant_id, batch_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX IF NOT EXISTS verification_batches_tenant_created ON verification_batches(tenant_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS verification_batches_completed ON verification_batches(completed_at)",
    "ALTER TABLE verification_batches ADD COLUMN IF NOT EXISTS worker_id TEXT",
    "ALTER TABLE verification_batches ADD COLUMN IF NOT EXISTS lease_expires_at TEXT",
    "CREATE INDEX IF NOT EXISTS verification_batches_lease ON verification_batches(status, lease_expires_at)",
    "CREATE INDEX IF NOT EXISTS verification_batch_webhooks_due ON verification_batch_webhook_events(delivered_at, next_attempt_at, locked_until)",
    "CREATE UNIQUE INDEX IF NOT EXISTS verification_batches_idempotency ON verification_batches(tenant_id, idempotency_key_hash) WHERE idempotency_key_hash IS NOT NULL",
    "ALTER TABLE verification_batches ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE verification_batches FORCE ROW LEVEL SECURITY",
    "ALTER TABLE verification_batch_items ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE verification_batch_items FORCE ROW LEVEL SECURITY",
    "ALTER TABLE verification_batch_webhook_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE verification_batch_webhook_events FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS verification_batches_tenant_policy ON verification_batches",
    "CREATE POLICY verification_batches_tenant_policy ON verification_batches USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS verification_batch_items_tenant_policy ON verification_batch_items",
    "CREATE POLICY verification_batch_items_tenant_policy ON verification_batch_items USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS verification_batch_webhooks_tenant_policy ON verification_batch_webhook_events",
    "CREATE POLICY verification_batch_webhooks_tenant_policy ON verification_batch_webhook_events USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
)


def _dsn(*, tenant_id: str | None) -> str:
    name = "GROUNDED_BATCH_WORKER_DATABASE_URL" if tenant_id is None else "GROUNDED_BATCH_DATABASE_URL"
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for the PostgreSQL batch backend.")
    return value


def _initialize_schema(dsn: str) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_READY:
            return
        import psycopg

        migration_dsn = os.environ.get("GROUNDED_BATCH_MIGRATION_DATABASE_URL", "").strip() or dsn
        try:
            with psycopg.connect(migration_dsn) as connection:
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (_BATCH_ADVISORY_LOCK,))
                for statement in _SCHEMA:
                    connection.execute(statement)
                runtime_role = os.environ.get("GROUNDED_BATCH_RUNTIME_DATABASE_ROLE", "").strip()
                worker_role = os.environ.get("GROUNDED_BATCH_WORKER_DATABASE_ROLE", "").strip()
                for role in (runtime_role, worker_role):
                    if role and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", role):
                        raise RuntimeError("A configured PostgreSQL batch role name is invalid.")
                if not runtime_role or not worker_role or runtime_role == worker_role:
                    raise RuntimeError("Distinct runtime and worker PostgreSQL batch roles are required.")
                configured_roles = connection.execute(
                    "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles "
                    "WHERE rolname IN (%s, %s)",
                    (runtime_role, worker_role),
                ).fetchall()
                if len(configured_roles) != 2 or any(row[1] or row[2] for row in configured_roles):
                    raise RuntimeError("Batch runtime and worker database roles must exist without RLS bypass.")
                from psycopg import sql

                for table in (
                    "verification_batches",
                    "verification_batch_items",
                    "verification_batch_webhook_events",
                ):
                    policy = f"{table}_worker_policy"
                    connection.execute(
                        sql.SQL("DROP POLICY IF EXISTS {} ON {}")
                        .format(sql.Identifier(policy), sql.Identifier(table)),
                    )
                    connection.execute(
                        sql.SQL("CREATE POLICY {} ON {} TO {} USING (true) WITH CHECK (true)")
                        .format(sql.Identifier(policy), sql.Identifier(table), sql.Identifier(worker_role)),
                    )
                if runtime_role:
                    connection.execute(
                        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON verification_batches, "
                                "verification_batch_items, verification_batch_webhook_events TO {}")
                        .format(sql.Identifier(runtime_role)),
                    )
                if worker_role:
                    connection.execute(
                        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON verification_batches, "
                                "verification_batch_items, verification_batch_webhook_events TO {}")
                        .format(sql.Identifier(worker_role)),
                    )
                connection.commit()
        except psycopg.Error as error:
            raise RuntimeError("The PostgreSQL batch schema could not be initialized.") from error
        _SCHEMA_READY = True


def connect(tenant_id: str | None) -> PostgresConnection:
    """Open a tenant-scoped or worker connection and ensure schema is ready."""
    import psycopg

    dsn = _dsn(tenant_id=tenant_id)
    try:
        _check_schema(dsn)
        connection = psycopg.connect(dsn, autocommit=True, row_factory=_row_factory)
        if tenant_id is not None:
            connection.execute("SELECT set_config('grounded.tenant_id', %s, false)", (tenant_id,))
        return PostgresConnection(connection)
    except psycopg.Error as error:
        raise RuntimeError("The PostgreSQL batch store could not be opened.") from error


def _check_schema(dsn: str) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_READY:
            return
        import psycopg

        try:
            with psycopg.connect(dsn) as connection:
                rows = connection.execute(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                    "FROM pg_class c WHERE c.oid IN ("
                    "to_regclass('public.verification_batches'), "
                    "to_regclass('public.verification_batch_items'), "
                    "to_regclass('public.verification_batch_webhook_events'))",
                ).fetchall()
                if len(rows) != 3 or any(not row[1] or not row[2] for row in rows):
                    raise RuntimeError("PostgreSQL batch schema is missing or row security is not enforced.")
                policies = connection.execute(
                    "SELECT policyname FROM pg_policies WHERE schemaname = 'public' "
                    "AND tablename IN ('verification_batches', 'verification_batch_items', "
                    "'verification_batch_webhook_events')",
                ).fetchall()
                if len(policies) != 6:
                    raise RuntimeError("PostgreSQL batch row-security policies are incomplete.")
        except psycopg.Error as error:
            raise RuntimeError("The PostgreSQL batch schema is not ready; run the batch migration command.") from error
        _SCHEMA_READY = True


def reset_schema_cache_for_tests() -> None:
    """Reset per-process schema state for isolated integration tests."""
    global _SCHEMA_READY
    with _SCHEMA_LOCK:
        _SCHEMA_READY = False


def main() -> None:
    """Apply the PostgreSQL batch schema as an explicit deployment step."""
    parser = argparse.ArgumentParser(description="Manage the PostgreSQL batch schema.")
    parser.add_argument("command", choices=("migrate",))
    parser.parse_args()
    migration_dsn = os.environ.get("GROUNDED_BATCH_MIGRATION_DATABASE_URL", "").strip()
    if not migration_dsn:
        parser.error("GROUNDED_BATCH_MIGRATION_DATABASE_URL must be set for migrations.")
    _initialize_schema(migration_dsn)


if __name__ == "__main__":
    main()
