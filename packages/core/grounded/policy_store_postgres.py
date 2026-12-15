"""PostgreSQL policy history with forced tenant RLS and an append-only ledger."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
import os
import re
import threading
from typing import Any, Iterator, cast

from filelock import Timeout as FileLockTimeout
import rfc8785
from jsonschema import Draft202012Validator, FormatChecker

from grounded.policy_signing import verify_publication
from grounded.policy_store import (
    PostgresPolicyStoreRoot,
    _EVENT_FIELDS,
    _HASH_PATTERN,
    _event_hash,
    _policy_store_anchor_schema,
    _utc_timestamp,
    verify_policy_store_backup,
)


_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False
_ADVISORY_LOCK_NAMESPACE = 681205118
_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_ROLE_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}\Z")
_STORE_LABEL = "postgresql:grounded_policy_store"


class PostgresPolicyStoreError(RuntimeError):
    """Database configuration, schema, or availability error for policy history."""


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS public.grounded_policy_publications (
        tenant_id TEXT NOT NULL CHECK (tenant_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'),
        publication_hash TEXT NOT NULL CHECK (publication_hash ~ '^sha256:[0-9a-f]{64}$'),
        payload TEXT NOT NULL CHECK (jsonb_typeof(payload::jsonb) = 'object'),
        stored_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (tenant_id, publication_hash)
    )""",
    """CREATE TABLE IF NOT EXISTS public.grounded_policy_events (
        tenant_id TEXT NOT NULL CHECK (tenant_id ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$'),
        sequence BIGINT NOT NULL CHECK (sequence > 0),
        action TEXT NOT NULL CHECK (action IN ('publish', 'activate')),
        publication_hash TEXT NOT NULL CHECK (publication_hash ~ '^sha256:[0-9a-f]{64}$'),
        previous_event_hash TEXT CHECK (previous_event_hash IS NULL OR previous_event_hash ~ '^sha256:[0-9a-f]{64}$'),
        event_hash TEXT NOT NULL CHECK (event_hash ~ '^sha256:[0-9a-f]{64}$'),
        recorded_at TEXT NOT NULL,
        payload TEXT NOT NULL CHECK (
            jsonb_typeof(payload::jsonb) = 'object'
            AND payload::jsonb->>'schema_version' = '0.1'
            AND (payload::jsonb->>'sequence')::BIGINT = sequence
            AND payload::jsonb->>'action' = action
            AND payload::jsonb->>'publication_hash' = publication_hash
            AND payload::jsonb->>'event_hash' = event_hash
            AND payload::jsonb->>'recorded_at' = recorded_at
            AND (payload::jsonb->'previous_event_hash') IS NOT DISTINCT FROM
                CASE WHEN previous_event_hash IS NULL THEN 'null'::jsonb ELSE to_jsonb(previous_event_hash) END
        ),
        PRIMARY KEY (tenant_id, sequence),
        UNIQUE (tenant_id, event_hash),
        FOREIGN KEY (tenant_id, publication_hash)
            REFERENCES public.grounded_policy_publications (tenant_id, publication_hash)
    )""",
    "ALTER TABLE public.grounded_policy_publications ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE public.grounded_policy_publications FORCE ROW LEVEL SECURITY",
    "ALTER TABLE public.grounded_policy_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE public.grounded_policy_events FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS grounded_policy_publications_tenant_policy ON public.grounded_policy_publications",
    "CREATE POLICY grounded_policy_publications_tenant_policy ON public.grounded_policy_publications "
    "USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) "
    "WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS grounded_policy_events_tenant_policy ON public.grounded_policy_events",
    "CREATE POLICY grounded_policy_events_tenant_policy ON public.grounded_policy_events "
    "USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) "
    "WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    """CREATE OR REPLACE FUNCTION public.grounded_guard_policy_history_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'signed policy history is append-only';
        END; $$""",
    "DROP TRIGGER IF EXISTS grounded_policy_publications_immutable ON public.grounded_policy_publications",
    "CREATE TRIGGER grounded_policy_publications_immutable BEFORE UPDATE OR DELETE ON public.grounded_policy_publications "
    "FOR EACH ROW EXECUTE FUNCTION public.grounded_guard_policy_history_mutation()",
    "DROP TRIGGER IF EXISTS grounded_policy_events_immutable ON public.grounded_policy_events",
    "CREATE TRIGGER grounded_policy_events_immutable BEFORE UPDATE OR DELETE ON public.grounded_policy_events "
    "FOR EACH ROW EXECUTE FUNCTION public.grounded_guard_policy_history_mutation()",
)


class PostgresPolicyStoreLockTimeout(FileLockTimeout):
    """A tenant policy-store advisory lock exceeded its configured wait."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


def _tenant_id(value: str) -> str:
    if not isinstance(value, str) or not _TENANT_ID_PATTERN.fullmatch(value):
        raise ValueError("Policy store tenant ID is missing or invalid.")
    return value


def _dsn(*, migration: bool = False) -> str:
    name = "GROUNDED_POLICY_STORE_MIGRATION_DATABASE_URL" if migration else "GROUNDED_POLICY_STORE_DATABASE_URL"
    value = os.environ.get(name, "").strip()
    if not value:
        raise PostgresPolicyStoreError(f"{name} is required for the PostgreSQL policy store.")
    return value


def _runtime_role() -> str:
    value = os.environ.get("GROUNDED_POLICY_STORE_RUNTIME_DATABASE_ROLE", "").strip()
    if not _ROLE_PATTERN.fullmatch(value):
        raise PostgresPolicyStoreError("GROUNDED_POLICY_STORE_RUNTIME_DATABASE_ROLE must name the restricted runtime role.")
    return value


def _check_schema(dsn: str) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_READY:
            return
        import psycopg

        role_name = _runtime_role()
        try:
            with psycopg.connect(dsn) as connection:
                tables = connection.execute(
                    "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, r.rolname "
                    "FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner "
                    "WHERE c.oid IN (to_regclass('public.grounded_policy_publications'), "
                    "to_regclass('public.grounded_policy_events'))",
                ).fetchall()
                if (len(tables) != 2 or any(not row[1] or not row[2] for row in tables)
                        or {row[0] for row in tables} != {"grounded_policy_publications", "grounded_policy_events"}
                        or any(row[3] == role_name for row in tables)):
                    raise PostgresPolicyStoreError("PostgreSQL policy store tables are missing, runtime-owned, or lack forced RLS.")
                triggers = connection.execute(
                    "SELECT tgname, tgenabled FROM pg_trigger WHERE NOT tgisinternal AND tgname IN "
                    "('grounded_policy_publications_immutable', 'grounded_policy_events_immutable')",
                ).fetchall()
                if len(triggers) != 2 or any(row[1] != "O" for row in triggers):
                    raise PostgresPolicyStoreError("PostgreSQL policy store append-only triggers are missing or disabled.")
                policies = connection.execute(
                    "SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies "
                    "WHERE schemaname = 'public' AND tablename IN "
                    "('grounded_policy_publications', 'grounded_policy_events')",
                ).fetchall()
                expected = {
                    ("grounded_policy_publications", "grounded_policy_publications_tenant_policy"),
                    ("grounded_policy_events", "grounded_policy_events_tenant_policy"),
                }
                if (len(policies) != 2 or {(row[0], row[1]) for row in policies} != expected
                        or any(row[2] != "ALL" or "grounded.tenant_id" not in (row[3] or "")
                               or "grounded.tenant_id" not in (row[4] or "") for row in policies)):
                    raise PostgresPolicyStoreError("PostgreSQL policy store tenant row-security policies are incomplete.")
                role = connection.execute(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, current_user = %s "
                    "FROM pg_roles WHERE rolname = current_user",
                    (role_name,),
                ).fetchone()
                if role is None or any(role[index] for index in range(4)) or not role[4]:
                    raise PostgresPolicyStoreError("PostgreSQL policy store runtime connection role is elevated or unexpected.")
                privileges = connection.execute(
                    "SELECT has_schema_privilege(current_user, 'public', 'USAGE'), "
                    "has_schema_privilege(current_user, 'public', 'CREATE'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_publications', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_publications', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_publications', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_publications', 'DELETE'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_events', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_events', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_events', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_policy_events', 'DELETE')",
                ).fetchone()
                if (privileges is None or privileges[0] is not True or privileges[1] is not False
                        or privileges[2] is not True or privileges[3] is not True
                        or any(privileges[index] is not False for index in (4, 5))
                        or privileges[6] is not True or privileges[7] is not True
                        or any(privileges[index] is not False for index in (8, 9))):
                    raise PostgresPolicyStoreError("PostgreSQL policy store runtime privileges are unsafe or incomplete.")
                elevated_membership = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_roles elevated WHERE (elevated.rolsuper OR elevated.rolbypassrls) "
                    "AND pg_has_role(current_user, elevated.rolname, 'MEMBER'))",
                ).fetchone()
                if elevated_membership is None or elevated_membership[0]:
                    raise PostgresPolicyStoreError("PostgreSQL policy store runtime role inherits an elevated role.")
        except psycopg.Error as error:
            raise PostgresPolicyStoreError("PostgreSQL policy store schema is not ready; run the policy-store migration command.") from error
        _SCHEMA_READY = True


def _connect(tenant_id: str) -> Any:
    import psycopg

    tenant = _tenant_id(tenant_id)
    dsn = _dsn()
    _check_schema(dsn)
    connection: Any | None = None
    try:
        connection = psycopg.connect(dsn, autocommit=True)
        connection.execute("SELECT set_config('grounded.tenant_id', %s, false)", (tenant,))
        return connection
    except psycopg.Error as error:
        if connection is not None:
            connection.close()
        raise PostgresPolicyStoreError("PostgreSQL policy store connection could not be opened.") from error


def _lock_timeout_milliseconds() -> int:
    raw = os.environ.get("GROUNDED_POLICY_STORE_LOCK_TIMEOUT_SECONDS", "5")
    try:
        seconds = float(raw)
    except ValueError as error:
        raise ValueError("GROUNDED_POLICY_STORE_LOCK_TIMEOUT_SECONDS must be between 0.1 and 300 seconds.") from error
    if not 0.1 <= seconds <= 300:
        raise ValueError("GROUNDED_POLICY_STORE_LOCK_TIMEOUT_SECONDS must be between 0.1 and 300 seconds.")
    return max(1, int(seconds * 1000))


@contextmanager
def _locked(root: PostgresPolicyStoreRoot) -> Iterator[Any]:
    import psycopg

    tenant = _tenant_id(root.tenant_id)
    connection = _connect(tenant)
    try:
        with connection.transaction():
            connection.execute(
                "SELECT set_config('lock_timeout', %s, true)", (f"{_lock_timeout_milliseconds()}ms",),
            )
            connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (_ADVISORY_LOCK_NAMESPACE, tenant))
            yield connection
    except psycopg.Error as error:
        if getattr(error, "sqlstate", None) in {"55P03", "57014"}:
            raise PostgresPolicyStoreLockTimeout("PostgreSQL policy store is busy; retry the request.") from error
        raise PostgresPolicyStoreError("PostgreSQL policy store operation failed.") from error
    finally:
        connection.close()


def _decode_event(payload: str, sequence: int) -> dict[str, Any]:
    from grounded.serialization import load_json

    value = load_json(payload.encode("utf-8"))
    if not isinstance(value, dict) or set(value) != _EVENT_FIELDS:
        raise ValueError(f"Invalid PostgreSQL policy event at sequence {sequence}.")
    return cast(dict[str, Any], value)


def _read_events(connection: Any) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT sequence, payload FROM public.grounded_policy_events ORDER BY sequence",
    ).fetchall()
    events: list[dict[str, Any]] = []
    previous_hash: str | None = None
    previous_time: datetime | None = None
    for expected_sequence, row in enumerate(rows, start=1):
        sequence, payload = row
        event = _decode_event(payload, expected_sequence)
        if (
            type(sequence) is not int or sequence != expected_sequence
            or event["schema_version"] != "0.1" or type(event["sequence"]) is not int
            or event["sequence"] != expected_sequence
            or not isinstance(event["action"], str) or event["action"] not in {"publish", "activate"}
            or event["previous_event_hash"] != previous_hash
            or not isinstance(event["recorded_at"], str)
        ):
            raise ValueError(f"Broken PostgreSQL policy event sequence or chain at {expected_sequence}.")
        recorded_at = _utc_timestamp(event["recorded_at"], "Policy event timestamp")
        if previous_time is not None and recorded_at <= previous_time:
            raise ValueError(f"PostgreSQL policy event timestamps do not increase at {expected_sequence}.")
        publication_hash = event["publication_hash"]
        if not isinstance(publication_hash, str) or _HASH_PATTERN.fullmatch(publication_hash) is None:
            raise ValueError(f"Invalid PostgreSQL policy publication reference at {expected_sequence}.")
        if not isinstance(event["event_hash"], str) or _event_hash(event) != event["event_hash"]:
            raise ValueError(f"PostgreSQL policy event integrity check failed at {expected_sequence}.")
        events.append(event)
        previous_hash, previous_time = event["event_hash"], recorded_at
    return events


def _load_publications(connection: Any) -> dict[str, dict[str, Any]]:
    from grounded.serialization import load_json

    rows = connection.execute(
        "SELECT publication_hash, payload FROM public.grounded_policy_publications ORDER BY publication_hash",
    ).fetchall()
    publications: dict[str, dict[str, Any]] = {}
    for publication_hash, payload in rows:
        value = load_json(payload.encode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError(f"PostgreSQL policy publication {publication_hash} is not an object.")
        publications[publication_hash] = cast(dict[str, Any], value)
    return publications


def _verify_referenced_publications(
    publications: dict[str, dict[str, Any]], events: list[dict[str, Any]], keyring: object,
) -> dict[str, dict[str, Any]]:
    verified: dict[str, dict[str, Any]] = {}
    for event in events:
        publication_hash = event["publication_hash"]
        if publication_hash in verified:
            continue
        artifact = publications.get(publication_hash)
        if artifact is None:
            raise ValueError(f"PostgreSQL policy event references missing publication {publication_hash}.")
        summary = verify_publication(artifact, keyring)
        if summary["publication_hash"] != publication_hash:
            raise ValueError(f"PostgreSQL policy publication does not match its content address {publication_hash}.")
        verified[publication_hash] = summary
    return verified


def _summary(events: list[dict[str, Any]], verified: dict[str, dict[str, Any]]) -> dict[str, Any]:
    current_hash = events[-1]["publication_hash"] if events else None
    current = verified.get(current_hash) if current_hash is not None else None
    return {
        "schema_version": "0.1", "event_count": len(events), "publication_count": len(verified),
        "current_publication_hash": current_hash,
        "current_bundle_hash": current["bundle_hash"] if current else None,
        "current_snapshot_id": current["snapshot_id"] if current else None,
        "store": _STORE_LABEL,
    }


def _append_event(
    connection: Any, events: list[dict[str, Any]], action: str, publication_hash: str,
) -> dict[str, Any]:
    recorded_at = datetime.now(UTC)
    if events:
        previous_time = _utc_timestamp(events[-1]["recorded_at"], "Previous policy event timestamp")
        if recorded_at <= previous_time:
            recorded_at = previous_time + timedelta(microseconds=1)
    body: dict[str, Any] = {
        "schema_version": "0.1", "sequence": len(events) + 1, "action": action,
        "publication_hash": publication_hash,
        "previous_event_hash": events[-1]["event_hash"] if events else None,
        "recorded_at": recorded_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
    }
    body["event_hash"] = _event_hash(body)
    tenant = _tenant_id(cast(str, connection.execute(
        "SELECT current_setting('grounded.tenant_id')",
    ).fetchone()[0]))
    connection.execute(
        "INSERT INTO public.grounded_policy_events "
        "(tenant_id, sequence, action, publication_hash, previous_event_hash, event_hash, recorded_at, payload) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant, body["sequence"], action, publication_hash, body["previous_event_hash"], body["event_hash"],
         body["recorded_at"], (rfc8785.dumps(body)).decode("utf-8")),
    )
    return body


def _install_publication(
    connection: Any, artifact: dict[str, Any], summary: dict[str, Any], keyring: object,
) -> dict[str, Any]:
    tenant = _tenant_id(cast(str, connection.execute(
        "SELECT current_setting('grounded.tenant_id')",
    ).fetchone()[0]))
    publication_hash = cast(str, summary["publication_hash"])
    payload = rfc8785.dumps(artifact).decode("utf-8")
    connection.execute(
        "INSERT INTO public.grounded_policy_publications (tenant_id, publication_hash, payload) "
        "VALUES (%s, %s, %s) ON CONFLICT (tenant_id, publication_hash) DO NOTHING",
        (tenant, publication_hash, payload),
    )
    stored = connection.execute(
        "SELECT payload FROM public.grounded_policy_publications WHERE publication_hash = %s",
        (publication_hash,),
    ).fetchone()
    if stored is None:
        raise ValueError("PostgreSQL policy publication was not persisted under the authenticated tenant.")
    from grounded.serialization import load_json

    existing = load_json(stored[0].encode("utf-8"))
    if not isinstance(existing, dict):
        raise ValueError("Existing PostgreSQL policy publication is not a JSON object.")
    existing_summary = verify_publication(existing, keyring)
    if existing_summary != summary:
        raise ValueError("Existing PostgreSQL publication does not match its content-addressed key.")
    return cast(dict[str, Any], existing)


def install_publication_postgres(
    root: PostgresPolicyStoreRoot, artifact: dict[str, Any], keyring: object,
) -> dict[str, Any]:
    summary = verify_publication(artifact, keyring)
    with _locked(root) as connection:
        events = _read_events(connection)
        existing = _install_publication(connection, artifact, summary, keyring)
        if verify_publication(existing, keyring)["publication_hash"] != summary["publication_hash"]:
            raise ValueError("Existing PostgreSQL publication does not match its content-addressed key.")
        if events and events[-1]["publication_hash"] == summary["publication_hash"]:
            verified = _verify_referenced_publications(_load_publications(connection), events, keyring)
            return {**_summary(events, verified), "action": "unchanged", "hot_cache_refreshed": False}
        prior_ids = {event["publication_hash"] for event in events}
        action = "activate" if summary["publication_hash"] in prior_ids else "publish"
        event = _append_event(connection, events, action, summary["publication_hash"])
        updated = [*events, event]
        verified = _verify_referenced_publications(_load_publications(connection), updated, keyring)
        return {**_summary(updated, verified), "action": action, "event_hash": event["event_hash"],
                "hot_cache_refreshed": False}


def activate_publication_postgres(
    root: PostgresPolicyStoreRoot, publication_hash: str, keyring: object,
) -> dict[str, Any]:
    if not isinstance(publication_hash, str) or _HASH_PATTERN.fullmatch(publication_hash) is None:
        raise ValueError("Publication hash must be a lowercase SHA-256 identifier.")
    with _locked(root) as connection:
        events = _read_events(connection)
        known = {event["publication_hash"] for event in events}
        if publication_hash not in known:
            raise ValueError(f"Publication {publication_hash} is not in this policy store.")
        publications = _load_publications(connection)
        artifact = publications.get(publication_hash)
        if artifact is None:
            raise ValueError(f"Policy store publication {publication_hash} is missing.")
        summary = verify_publication(artifact, keyring)
        if events[-1]["publication_hash"] == publication_hash:
            verified = _verify_referenced_publications(publications, events, keyring)
            return {**_summary(events, verified), "action": "unchanged", "hot_cache_refreshed": False}
        event = _append_event(connection, events, "activate", publication_hash)
        updated = [*events, event]
        verified = _verify_referenced_publications(publications, updated, keyring)
        return {**_summary(updated, verified), "action": "activate", "event_hash": event["event_hash"],
                "activated_publication_hash": summary["publication_hash"], "hot_cache_refreshed": False}


def inspect_policy_store_postgres(root: PostgresPolicyStoreRoot, keyring: object) -> dict[str, Any]:
    with _locked(root) as connection:
        events = _read_events(connection)
        verified = _verify_referenced_publications(_load_publications(connection), events, keyring)
        return {**_summary(events, verified), "valid": True, "hot_cache_refreshed": False,
                "events": [{"sequence": event["sequence"], "action": event["action"],
                            "publication_hash": event["publication_hash"], "recorded_at": event["recorded_at"],
                            "event_hash": event["event_hash"]} for event in events]}


def resolve_publication_at_postgres(
    root: PostgresPolicyStoreRoot, timestamp: str, keyring: object,
) -> dict[str, Any]:
    target = _utc_timestamp(timestamp, "Resolution timestamp")
    with _locked(root) as connection:
        events = _read_events(connection)
        selected: dict[str, Any] | None = None
        for event in events:
            if _utc_timestamp(event["recorded_at"], "Policy event timestamp") > target:
                break
            selected = event
        if selected is None:
            raise ValueError("No policy publication was active at the requested timestamp.")
        publications = _load_publications(connection)
        verified = _verify_referenced_publications(publications, events, keyring)
        publication_hash = selected["publication_hash"]
        artifact = publications.get(publication_hash)
        if artifact is None or verified[publication_hash]["publication_hash"] != publication_hash:
            raise ValueError("Resolved PostgreSQL policy publication failed integrity verification.")
        return {
            "schema_version": "0.1", "resolved_at": target.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "activation_event": {key: selected[key] for key in ("sequence", "action", "publication_hash", "recorded_at", "event_hash")},
            "publication": artifact,
        }


def export_policy_store_postgres(root: PostgresPolicyStoreRoot, keyring: object) -> dict[str, Any]:
    with _locked(root) as connection:
        events = _read_events(connection)
        publications = _load_publications(connection)
        _verify_referenced_publications(publications, events, keyring)
        objects: list[dict[str, Any]] = []
        for publication_hash, publication in sorted(publications.items()):
            verified = verify_publication(publication, keyring)
            if verified["publication_hash"] != publication_hash:
                raise ValueError("PostgreSQL publication does not match its content address.")
            objects.append({"publication_hash": publication_hash, "publication": publication})
        stored_hashes = {item["publication_hash"] for item in objects}
        if any(event["publication_hash"] not in stored_hashes for event in events):
            raise ValueError("PostgreSQL policy backup is missing a referenced publication.")
        body: dict[str, Any] = {
            "schema_version": "0.1",
            "created_at": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "events": events, "publications": objects,
        }
        body["backup_hash"] = "sha256:" + sha256(rfc8785.dumps(body)).hexdigest()
        return body


def restore_policy_store_postgres(
    root: PostgresPolicyStoreRoot, backup: object, keyring: object,
) -> dict[str, Any]:
    checked = verify_policy_store_backup(backup, keyring)
    if not isinstance(backup, dict) or not isinstance(backup.get("publications"), list) or not isinstance(backup.get("events"), list):
        raise ValueError("Policy store backup events and publications must be arrays.")
    publications = backup["publications"]
    events = backup["events"]
    with _locked(root) as connection:
        existing = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM public.grounded_policy_publications) OR "
            "EXISTS (SELECT 1 FROM public.grounded_policy_events)",
        ).fetchone()
        if existing is None or existing[0]:
            raise FileExistsError("PostgreSQL tenant policy store must be empty before restore.")
        tenant = _tenant_id(root.tenant_id)
        for record in publications:
            if not isinstance(record, dict) or not isinstance(record.get("publication_hash"), str):
                raise ValueError("Policy store backup contains an invalid publication record.")
            publication_hash = record["publication_hash"]
            publication = record.get("publication")
            if not isinstance(publication, dict):
                raise ValueError("Policy store backup publication must be a JSON object.")
            connection.execute(
                "INSERT INTO public.grounded_policy_publications (tenant_id, publication_hash, payload) "
                "VALUES (%s, %s, %s)",
                (tenant, publication_hash, rfc8785.dumps(publication).decode("utf-8")),
            )
        for event in events:
            if not isinstance(event, dict):
                raise ValueError("Policy store backup contains an invalid ledger event.")
            connection.execute(
                "INSERT INTO public.grounded_policy_events "
                "(tenant_id, sequence, action, publication_hash, previous_event_hash, event_hash, recorded_at, payload) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (tenant, event["sequence"], event["action"], event["publication_hash"],
                 event["previous_event_hash"], event["event_hash"], event["recorded_at"],
                 rfc8785.dumps(event).decode("utf-8")),
            )
        checked_events = _read_events(connection)
        stored_publications = _load_publications(connection)
        verified = _verify_referenced_publications(stored_publications, checked_events, keyring)
        return {
            "schema_version": "0.1", "restored": True, "backup_hash": checked["backup_hash"],
            "event_count": len(checked_events), "publication_count": len(verified), "store": _STORE_LABEL,
        }


def _anchor_for_date_postgres(
    connection: Any, anchor_date: date, keyring: object,
) -> dict[str, Any]:
    if anchor_date >= datetime.now(UTC).date():
        raise ValueError("Policy store anchor date must be a completed UTC day.")
    events = _read_events(connection)
    verified = _verify_referenced_publications(_load_publications(connection), events, keyring)
    end_of_date = datetime.combine(anchor_date + timedelta(days=1), time.min, tzinfo=UTC)
    dated_events = [event for event in events
                    if _utc_timestamp(event["recorded_at"], "Policy event timestamp") < end_of_date]
    if not dated_events:
        raise ValueError(f"Policy store has no verified ledger event on or before {anchor_date.isoformat()}.")
    event = dated_events[-1]
    body: dict[str, Any] = {
        "schema_version": "0.1", "anchor_date": anchor_date.isoformat(),
        "event_count": event["sequence"], "event_hash": event["event_hash"],
        "publication_count": len({item["publication_hash"] for item in dated_events}),
    }
    body["anchor_hash"] = "sha256:" + sha256(rfc8785.dumps(body)).hexdigest()
    if not verified:
        raise ValueError("Policy store anchor has no verified signed publications.")
    return body


def create_policy_store_anchor_postgres(
    root: PostgresPolicyStoreRoot, anchor_date: date, keyring: object,
) -> dict[str, Any]:
    with _locked(root) as connection:
        return _anchor_for_date_postgres(connection, anchor_date, keyring)


def verify_policy_store_anchor_postgres(
    root: PostgresPolicyStoreRoot, anchor: object, keyring: object,
) -> dict[str, Any]:
    fields = {"schema_version", "anchor_date", "event_count", "event_hash", "publication_count", "anchor_hash"}
    if not isinstance(anchor, dict) or set(anchor) != fields or anchor.get("schema_version") != "0.1":
        raise ValueError("Policy store anchor has an invalid structure or schema version.")
    errors = list(Draft202012Validator(
        _policy_store_anchor_schema(), format_checker=FormatChecker(),
    ).iter_errors(anchor))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid policy store anchor at {location}: {error.message}")
    if (type(anchor.get("event_count")) is not int or anchor["event_count"] < 1
            or type(anchor.get("publication_count")) is not int or anchor["publication_count"] < 1):
        raise ValueError("Policy store anchor counts must be positive integers.")
    for field in ("event_hash", "anchor_hash"):
        value = anchor.get(field)
        if not isinstance(value, str) or not _HASH_PATTERN.fullmatch(value):
            raise ValueError(f"Policy store anchor has an invalid {field}.")
    body = {key: value for key, value in anchor.items() if key != "anchor_hash"}
    if "sha256:" + sha256(rfc8785.dumps(body)).hexdigest() != anchor["anchor_hash"]:
        raise ValueError("Policy store anchor content hash does not match its contents.")
    raw_date = anchor.get("anchor_date")
    if not isinstance(raw_date, str):
        raise ValueError("Policy store anchor date must use YYYY-MM-DD.")
    try:
        anchor_date = date.fromisoformat(raw_date)
    except ValueError as error:
        raise ValueError("Policy store anchor date must use YYYY-MM-DD.") from error
    if anchor_date.isoformat() != raw_date:
        raise ValueError("Policy store anchor date must use canonical YYYY-MM-DD format.")
    with _locked(root) as connection:
        expected = _anchor_for_date_postgres(connection, anchor_date, keyring)
    if expected != anchor:
        raise ValueError("PostgreSQL policy store does not match the externally retained daily anchor.")
    return {"schema_version": "0.1", "valid": True, "anchor_date": raw_date,
            "event_count": anchor["event_count"], "event_hash": anchor["event_hash"],
            "anchor_hash": anchor["anchor_hash"]}


def main() -> None:
    """Apply the PostgreSQL policy-history schema as an explicit deployment step."""
    parser = argparse.ArgumentParser(description="Manage the PostgreSQL policy store schema.")
    parser.add_argument("command", choices=("migrate",))
    parser.parse_args()
    migration_dsn = _dsn(migration=True)
    runtime_role = _runtime_role()
    import psycopg
    from psycopg import sql

    try:
        with psycopg.connect(migration_dsn) as connection:
            with connection.transaction():
                migrator = connection.execute(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user",
                ).fetchone()
                if migrator is None or any(migrator[index] for index in range(4)):
                    raise RuntimeError("Policy store migrations must run as a dedicated non-elevated role.")
                elevated_membership = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_roles elevated WHERE (elevated.rolsuper OR elevated.rolbypassrls) "
                    "AND pg_has_role(current_user, elevated.rolname, 'MEMBER'))",
                ).fetchone()
                if elevated_membership is None or elevated_membership[0]:
                    raise RuntimeError("Policy store migrator must not inherit an elevated role.")
                encoding = connection.execute(
                    "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname = current_database()",
                ).fetchone()
                if encoding is None or encoding[0] != "UTF8":
                    raise RuntimeError("PostgreSQL policy store database must use UTF8 encoding.")
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_NAMESPACE,))
                for statement in _SCHEMA:
                    connection.execute(statement)
                role = connection.execute(
                    "SELECT rolsuper, rolbypassrls, rolname = current_user, "
                    "pg_has_role(rolname, current_user, 'MEMBER') FROM pg_roles WHERE rolname = %s",
                    (runtime_role,),
                ).fetchone()
                if role is None or role[0] or role[1] or role[2] or role[3]:
                    raise RuntimeError("Policy store runtime role must be separate from the migrator and lack RLS bypass.")
                elevated_runtime = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_roles elevated WHERE (elevated.rolsuper OR elevated.rolbypassrls) "
                    "AND pg_has_role(%s, elevated.rolname, 'MEMBER'))",
                    (runtime_role,),
                ).fetchone()
                if elevated_runtime is None or elevated_runtime[0]:
                    raise RuntimeError("Policy store runtime role must not inherit an elevated role.")
                owners = connection.execute(
                    "SELECT tableowner FROM pg_tables WHERE schemaname = 'public' AND tablename IN "
                    "('grounded_policy_publications', 'grounded_policy_events')",
                ).fetchall()
                if len(owners) != 2 or any(owner[0] == runtime_role for owner in owners):
                    raise RuntimeError("Policy store runtime role must not own the policy history tables.")
                connection.execute(
                    "REVOKE ALL ON public.grounded_policy_publications, public.grounded_policy_events FROM PUBLIC",
                )
                connection.execute(
                    sql.SQL("REVOKE ALL ON public.grounded_policy_publications, public.grounded_policy_events FROM {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute("REVOKE ALL ON FUNCTION public.grounded_guard_policy_history_mutation() FROM PUBLIC")
                connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                connection.execute(
                    sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA public TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT SELECT, INSERT ON public.grounded_policy_publications, "
                            "public.grounded_policy_events TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
    except psycopg.Error as error:
        raise RuntimeError("PostgreSQL policy store migration failed.") from error


if __name__ == "__main__":
    main()
