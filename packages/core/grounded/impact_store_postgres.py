"""PostgreSQL-backed tenant-isolated storage for candidate impact reviews."""

from __future__ import annotations

import argparse
import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any

from grounded.impact_contract import validate_impact_review
from grounded.impact_store import (
    _MAX_LOADED_BYTES,
    _MAX_REVIEW_BYTES,
    _MAX_REVIEWS,
    _MAX_STORED_BYTES,
    _MAX_STORED_REVIEWS,
    _canonical_review,
    _dependency_artifact,
    _hold_actor,
    _hold_digest,
    _hold_reason,
    _reject_duplicate_keys,
)

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False
_ADVISORY_LOCK_NAMESPACE = 948201
_TENANT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_ROLE_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}\Z")

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS grounded_impact_reviews (
        tenant_id TEXT NOT NULL CHECK(length(tenant_id) BETWEEN 1 AND 64),
        digest TEXT NOT NULL CHECK(digest ~ '^sha256:[0-9a-f]{64}$'),
        snapshot_id TEXT NOT NULL CHECK(length(snapshot_id) BETWEEN 1 AND 200),
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        payload TEXT NOT NULL,
        PRIMARY KEY (tenant_id, digest)
    )""",
    """CREATE TABLE IF NOT EXISTS grounded_impact_review_meta (
        tenant_id TEXT PRIMARY KEY CHECK(length(tenant_id) BETWEEN 1 AND 64),
        review_count BIGINT NOT NULL DEFAULT 0 CHECK(review_count >= 0),
        payload_bytes BIGINT NOT NULL DEFAULT 0 CHECK(payload_bytes >= 0)
    )""",
    """CREATE TABLE IF NOT EXISTS grounded_impact_review_retention_audit (
        event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_id TEXT NOT NULL CHECK(length(tenant_id) BETWEEN 1 AND 64),
        digest TEXT NOT NULL CHECK(digest ~ '^sha256:[0-9a-f]{64}$'),
        snapshot_id TEXT NOT NULL CHECK(length(snapshot_id) BETWEEN 1 AND 200),
        recorded_at TIMESTAMPTZ NOT NULL,
        deleted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
    )""",
    """CREATE TABLE IF NOT EXISTS grounded_impact_review_holds (
        tenant_id TEXT NOT NULL CHECK(length(tenant_id) BETWEEN 1 AND 64),
        digest TEXT NOT NULL CHECK(digest ~ '^sha256:[0-9a-f]{64}$'),
        reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),
        placed_by TEXT NOT NULL CHECK(length(placed_by) BETWEEN 1 AND 128),
        placed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (tenant_id, digest)
    )""",
    """CREATE TABLE IF NOT EXISTS grounded_impact_review_hold_audit (
        event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_id TEXT NOT NULL CHECK(length(tenant_id) BETWEEN 1 AND 64),
        digest TEXT NOT NULL CHECK(digest ~ '^sha256:[0-9a-f]{64}$'),
        action TEXT NOT NULL CHECK(action IN ('placed', 'released')),
        reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),
        actor TEXT NOT NULL CHECK(length(actor) BETWEEN 1 AND 128),
        occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
    )""",
    "CREATE INDEX IF NOT EXISTS grounded_impact_reviews_snapshot_idx ON grounded_impact_reviews(tenant_id, snapshot_id, recorded_at, digest)",
    "ALTER TABLE grounded_impact_reviews ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_reviews FORCE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_meta ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_meta FORCE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_retention_audit ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_retention_audit FORCE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_holds ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_holds FORCE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_hold_audit ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE grounded_impact_review_hold_audit FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS grounded_impact_reviews_tenant_policy ON grounded_impact_reviews",
    "CREATE POLICY grounded_impact_reviews_tenant_policy ON grounded_impact_reviews USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS grounded_impact_meta_tenant_policy ON grounded_impact_review_meta",
    "CREATE POLICY grounded_impact_meta_tenant_policy ON grounded_impact_review_meta USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS grounded_impact_audit_tenant_policy ON grounded_impact_review_retention_audit",
    "CREATE POLICY grounded_impact_audit_tenant_policy ON grounded_impact_review_retention_audit USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS grounded_impact_holds_tenant_policy ON grounded_impact_review_holds",
    "CREATE POLICY grounded_impact_holds_tenant_policy ON grounded_impact_review_holds USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    "DROP POLICY IF EXISTS grounded_impact_hold_audit_tenant_policy ON grounded_impact_review_hold_audit",
    "CREATE POLICY grounded_impact_hold_audit_tenant_policy ON grounded_impact_review_hold_audit USING (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('grounded.tenant_id', true), ''))",
    """CREATE OR REPLACE FUNCTION grounded_guard_impact_hold_audit_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'impact review hold audit is append-only';
        END; $$""",
    "DROP TRIGGER IF EXISTS grounded_impact_hold_audit_immutable ON grounded_impact_review_hold_audit",
    "CREATE TRIGGER grounded_impact_hold_audit_immutable BEFORE UPDATE OR DELETE ON grounded_impact_review_hold_audit FOR EACH ROW EXECUTE FUNCTION grounded_guard_impact_hold_audit_mutation()",
    """CREATE OR REPLACE FUNCTION grounded_guard_impact_retention_audit_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        RAISE EXCEPTION 'impact review retention audit is append-only';
        END; $$""",
    "DROP TRIGGER IF EXISTS grounded_impact_retention_audit_immutable ON grounded_impact_review_retention_audit",
    "CREATE TRIGGER grounded_impact_retention_audit_immutable BEFORE UPDATE OR DELETE ON grounded_impact_review_retention_audit FOR EACH ROW EXECUTE FUNCTION grounded_guard_impact_retention_audit_mutation()",
    """CREATE OR REPLACE FUNCTION grounded_guard_impact_review_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
        IF TG_OP = 'DELETE' AND current_setting('grounded.impact_retention_enabled', true) = 'on' THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'impact review records are append-only';
        END; $$""",
    "DROP TRIGGER IF EXISTS grounded_impact_reviews_immutable ON grounded_impact_reviews",
    "CREATE TRIGGER grounded_impact_reviews_immutable BEFORE UPDATE OR DELETE ON grounded_impact_reviews FOR EACH ROW EXECUTE FUNCTION grounded_guard_impact_review_mutation()",
    """CREATE OR REPLACE FUNCTION grounded_update_impact_review_meta() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$ BEGIN
        IF TG_OP = 'DELETE' THEN
            UPDATE public.grounded_impact_review_meta SET
                review_count = review_count - 1,
                payload_bytes = payload_bytes - octet_length(OLD.payload)
            WHERE tenant_id = OLD.tenant_id;
            RETURN OLD;
        END IF;
        INSERT INTO public.grounded_impact_review_meta(tenant_id, review_count, payload_bytes)
        VALUES (NEW.tenant_id, 1, octet_length(NEW.payload))
        ON CONFLICT (tenant_id) DO UPDATE SET
            review_count = public.grounded_impact_review_meta.review_count + 1,
            payload_bytes = public.grounded_impact_review_meta.payload_bytes + octet_length(NEW.payload);
        RETURN NEW;
        END; $$""",
    "DROP TRIGGER IF EXISTS grounded_impact_reviews_count_insert ON grounded_impact_reviews",
    "DROP TRIGGER IF EXISTS grounded_impact_reviews_count_delete ON grounded_impact_reviews",
    "CREATE TRIGGER grounded_impact_reviews_count_insert AFTER INSERT ON grounded_impact_reviews FOR EACH ROW EXECUTE FUNCTION grounded_update_impact_review_meta()",
    "CREATE TRIGGER grounded_impact_reviews_count_delete AFTER DELETE ON grounded_impact_reviews FOR EACH ROW EXECUTE FUNCTION grounded_update_impact_review_meta()",
    """CREATE OR REPLACE FUNCTION grounded_audit_impact_review_delete() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$ BEGIN
        INSERT INTO public.grounded_impact_review_retention_audit(tenant_id, digest, snapshot_id, recorded_at)
        VALUES (OLD.tenant_id, OLD.digest, OLD.snapshot_id, OLD.recorded_at);
        RETURN OLD;
        END; $$""",
    "DROP TRIGGER IF EXISTS grounded_impact_reviews_retention_audit ON grounded_impact_reviews",
    "CREATE TRIGGER grounded_impact_reviews_retention_audit AFTER DELETE ON grounded_impact_reviews FOR EACH ROW EXECUTE FUNCTION grounded_audit_impact_review_delete()",
    """CREATE OR REPLACE FUNCTION grounded_prune_impact_reviews(p_cutoff TIMESTAMPTZ, p_limit INTEGER)
        RETURNS INTEGER LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE scoped_tenant TEXT := NULLIF(current_setting('grounded.tenant_id', true), '');
        removed INTEGER;
        BEGIN
        IF scoped_tenant IS NULL OR p_cutoff IS NULL OR p_cutoff >= clock_timestamp()
           OR p_limit IS NULL OR p_limit < 1 OR p_limit > 10000 THEN
            RAISE EXCEPTION 'invalid tenant retention request';
        END IF;
        PERFORM pg_advisory_xact_lock(948201, hashtext(scoped_tenant));
        PERFORM set_config('grounded.impact_retention_enabled', 'on', true);
        DELETE FROM public.grounded_impact_reviews AS review
        WHERE review.tenant_id = scoped_tenant AND review.recorded_at <= p_cutoff
          AND NOT EXISTS (SELECT 1 FROM public.grounded_impact_review_holds hold
                          WHERE hold.tenant_id = scoped_tenant AND hold.digest = review.digest)
          AND review.digest IN (
            SELECT candidate.digest FROM public.grounded_impact_reviews AS candidate
            WHERE candidate.tenant_id = scoped_tenant AND candidate.recorded_at <= p_cutoff
            ORDER BY candidate.recorded_at, candidate.digest LIMIT p_limit
          );
        GET DIAGNOSTICS removed = ROW_COUNT;
        PERFORM set_config('grounded.impact_retention_enabled', 'off', true);
        RETURN removed;
        END; $$""",
    """CREATE OR REPLACE FUNCTION grounded_place_impact_review_hold(p_digest TEXT, p_reason TEXT, p_actor TEXT)
        RETURNS TABLE(held BOOLEAN, reason TEXT, actor TEXT, occurred_at TIMESTAMPTZ, changed BOOLEAN)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE scoped_tenant TEXT := NULLIF(current_setting('grounded.tenant_id', true), '');
        placed grounded_impact_review_holds%ROWTYPE;
        inserted_count INTEGER;
        BEGIN
        IF scoped_tenant IS NULL OR p_digest !~ '^sha256:[0-9a-f]{64}$'
           OR p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 1 AND 500
           OR p_actor IS NULL OR length(btrim(p_actor)) NOT BETWEEN 1 AND 128 THEN
            RAISE EXCEPTION 'invalid tenant legal hold request';
        END IF;
        PERFORM pg_advisory_xact_lock(948201, hashtext(scoped_tenant));
        IF NOT EXISTS (SELECT 1 FROM public.grounded_impact_reviews review
                       WHERE review.tenant_id = scoped_tenant AND review.digest = p_digest) THEN
            RAISE EXCEPTION 'impact review digest does not exist in this tenant';
        END IF;
        INSERT INTO public.grounded_impact_review_holds(tenant_id, digest, reason, placed_by)
        VALUES (scoped_tenant, p_digest, btrim(p_reason), btrim(p_actor)) ON CONFLICT DO NOTHING;
        GET DIAGNOSTICS inserted_count = ROW_COUNT;
        SELECT * INTO placed FROM public.grounded_impact_review_holds h
        WHERE h.tenant_id = scoped_tenant AND h.digest = p_digest;
        IF inserted_count = 1 THEN
            INSERT INTO public.grounded_impact_review_hold_audit(tenant_id, digest, action, reason, actor)
            VALUES (scoped_tenant, p_digest, 'placed', placed.reason, placed.placed_by);
        END IF;
        RETURN QUERY SELECT TRUE, placed.reason, placed.placed_by, placed.placed_at, inserted_count = 1;
        END; $$""",
    """CREATE OR REPLACE FUNCTION grounded_release_impact_review_hold(p_digest TEXT, p_reason TEXT, p_actor TEXT)
        RETURNS TABLE(held BOOLEAN, reason TEXT, actor TEXT, occurred_at TIMESTAMPTZ, changed BOOLEAN)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE scoped_tenant TEXT := NULLIF(current_setting('grounded.tenant_id', true), '');
        removed grounded_impact_review_holds%ROWTYPE;
        BEGIN
        IF scoped_tenant IS NULL OR p_digest !~ '^sha256:[0-9a-f]{64}$'
           OR p_reason IS NULL OR length(btrim(p_reason)) NOT BETWEEN 1 AND 500
           OR p_actor IS NULL OR length(btrim(p_actor)) NOT BETWEEN 1 AND 128 THEN
            RAISE EXCEPTION 'invalid tenant legal hold release request';
        END IF;
        PERFORM pg_advisory_xact_lock(948201, hashtext(scoped_tenant));
        DELETE FROM public.grounded_impact_review_holds h
        WHERE h.tenant_id = scoped_tenant AND h.digest = p_digest RETURNING * INTO removed;
        IF NOT FOUND THEN RAISE EXCEPTION 'impact review digest has no active legal hold'; END IF;
        INSERT INTO public.grounded_impact_review_hold_audit(tenant_id, digest, action, reason, actor)
        VALUES (scoped_tenant, p_digest, 'released', btrim(p_reason), btrim(p_actor));
        RETURN QUERY SELECT FALSE, btrim(p_reason), btrim(p_actor), clock_timestamp(), TRUE;
        END; $$""",
    """CREATE OR REPLACE FUNCTION grounded_list_impact_review_hold_audit(p_limit INTEGER, p_offset INTEGER)
        RETURNS TABLE(digest TEXT, action TEXT, reason TEXT, actor TEXT, occurred_at TIMESTAMPTZ)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE scoped_tenant TEXT := NULLIF(current_setting('grounded.tenant_id', true), '');
        BEGIN
        IF scoped_tenant IS NULL OR p_limit IS NULL OR p_limit < 1 OR p_limit > 1000
           OR p_offset IS NULL OR p_offset < 0 OR p_offset > 1000000 THEN
            RAISE EXCEPTION 'invalid tenant hold audit listing request';
        END IF;
        RETURN QUERY SELECT event.digest, event.action, event.reason, event.actor, event.occurred_at
        FROM public.grounded_impact_review_hold_audit event
        WHERE event.tenant_id = scoped_tenant ORDER BY event.event_id DESC
        LIMIT p_limit OFFSET p_offset;
        END; $$""",
    """CREATE OR REPLACE FUNCTION grounded_list_impact_review_retention_audit(p_limit INTEGER, p_offset INTEGER)
        RETURNS TABLE(digest TEXT, snapshot_id TEXT, recorded_at TIMESTAMPTZ, deleted_at TIMESTAMPTZ)
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE scoped_tenant TEXT := NULLIF(current_setting('grounded.tenant_id', true), '');
        BEGIN
        IF scoped_tenant IS NULL OR p_limit IS NULL OR p_limit < 1 OR p_limit > 1000
           OR p_offset IS NULL OR p_offset < 0 OR p_offset > 1000000 THEN
            RAISE EXCEPTION 'invalid tenant retention audit listing request';
        END IF;
        RETURN QUERY SELECT event.digest, event.snapshot_id, event.recorded_at, event.deleted_at
        FROM public.grounded_impact_review_retention_audit event
        WHERE event.tenant_id = scoped_tenant ORDER BY event.event_id DESC
        LIMIT p_limit OFFSET p_offset;
        END; $$""",
)


def _dsn(*, migration: bool = False) -> str:
    name = "GROUNDED_IMPACT_REVIEW_MIGRATION_DATABASE_URL" if migration else "GROUNDED_IMPACT_REVIEW_DATABASE_URL"
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for the PostgreSQL impact review store.")
    return value


def _tenant_id(value: str) -> str:
    if not isinstance(value, str) or not _TENANT_ID_PATTERN.fullmatch(value):
        raise ValueError("Impact review tenant ID is missing or invalid.")
    return value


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
                tables = connection.execute(
                    "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                    "WHERE oid IN (to_regclass('public.grounded_impact_reviews'), "
                    "to_regclass('public.grounded_impact_review_meta'), "
                    "to_regclass('public.grounded_impact_review_retention_audit'), "
                    "to_regclass('public.grounded_impact_review_holds'), "
                    "to_regclass('public.grounded_impact_review_hold_audit'))",
                ).fetchall()
                if len(tables) != 5 or any(not row[1] or not row[2] for row in tables):
                    raise RuntimeError("PostgreSQL impact review schema is missing or row security is not forced.")
                triggers = connection.execute(
                    "SELECT tgname, tgenabled FROM pg_trigger WHERE NOT tgisinternal AND tgname IN "
                    "('grounded_impact_reviews_immutable', 'grounded_impact_reviews_count_insert', "
                    "'grounded_impact_reviews_count_delete', 'grounded_impact_reviews_retention_audit', "
                    "'grounded_impact_retention_audit_immutable', 'grounded_impact_hold_audit_immutable')",
                ).fetchall()
                if len(triggers) != 6 or any(row[1] != "O" for row in triggers):
                    raise RuntimeError("PostgreSQL impact review append-only, retention-audit, or quota triggers are missing.")
                policies = connection.execute(
                    "SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies WHERE schemaname = 'public' "
                    "AND tablename IN ('grounded_impact_reviews', 'grounded_impact_review_meta', "
                    "'grounded_impact_review_retention_audit', 'grounded_impact_review_holds', "
                    "'grounded_impact_review_hold_audit')",
                ).fetchall()
                expected_policies = {
                    ("grounded_impact_reviews", "grounded_impact_reviews_tenant_policy"),
                    ("grounded_impact_review_meta", "grounded_impact_meta_tenant_policy"),
                    ("grounded_impact_review_retention_audit", "grounded_impact_audit_tenant_policy"),
                    ("grounded_impact_review_holds", "grounded_impact_holds_tenant_policy"),
                    ("grounded_impact_review_hold_audit", "grounded_impact_hold_audit_tenant_policy"),
                }
                if (len(policies) != 5 or {(row[0], row[1]) for row in policies} != expected_policies
                        or any(row[2] != "ALL" or "grounded.tenant_id" not in (row[3] or "")
                               or "grounded.tenant_id" not in (row[4] or "") for row in policies)):
                    raise RuntimeError("PostgreSQL impact review tenant policies are incomplete.")
                functions = connection.execute(
                    "SELECT p.proname, p.prosecdef, COALESCE(array_to_string(p.proconfig, ','), ''), "
                    "r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb, r.rolname "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "JOIN pg_roles r ON r.oid = p.proowner "
                    "WHERE n.nspname = 'public' AND p.proname IN "
                    "('grounded_guard_impact_review_mutation', 'grounded_guard_impact_retention_audit_mutation', "
                    "'grounded_update_impact_review_meta', "
                    "'grounded_audit_impact_review_delete', 'grounded_prune_impact_reviews', "
                    "'grounded_guard_impact_hold_audit_mutation', 'grounded_place_impact_review_hold', "
                    "'grounded_release_impact_review_hold', 'grounded_list_impact_review_hold_audit', "
                    "'grounded_list_impact_review_retention_audit')",
                ).fetchall()
                function_security = {row[0]: row[1:] for row in functions}
                secure_definers = ("grounded_update_impact_review_meta", "grounded_audit_impact_review_delete",
                                   "grounded_prune_impact_reviews", "grounded_place_impact_review_hold",
                                   "grounded_release_impact_review_hold", "grounded_list_impact_review_hold_audit",
                                   "grounded_list_impact_review_retention_audit")
                if (len(functions) != 10 or function_security.get("grounded_guard_impact_review_mutation", (True,))[0] is not False
                        or function_security.get("grounded_guard_impact_retention_audit_mutation", (True,))[0] is not False
                        or function_security.get("grounded_guard_impact_hold_audit_mutation", (True,))[0] is not False
                        or function_security.get("grounded_update_impact_review_meta", (False, ""))[0] is not True
                        or any(function_security.get(name, (False, ""))[0] is not True
                               or "search_path=pg_catalog, public" not in function_security[name][1]
                               for name in secure_definers)):
                    raise RuntimeError("PostgreSQL impact review trigger functions are not configured safely.")
                if (any(any(function_security[name][index] for index in (2, 3, 4, 5))
                           for name in secure_definers)
                        or len({function_security[name][6] for name in secure_definers}) != 1):
                    raise RuntimeError("PostgreSQL impact review security-definer owners must share one non-elevated role.")
                role = connection.execute(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user",
                ).fetchone()
                if role is None or any(role[index] for index in range(4)):
                    raise RuntimeError("PostgreSQL impact review runtime connection role has elevated privileges.")
                schema_privileges = connection.execute(
                    "SELECT has_schema_privilege(current_user, 'public', 'USAGE'), "
                    "has_schema_privilege(current_user, 'public', 'CREATE')",
                ).fetchone()
                if schema_privileges is None or schema_privileges[0] is not True or schema_privileges[1] is not False:
                    raise RuntimeError("PostgreSQL impact review runtime schema privileges are unsafe or incomplete.")
                permissions = connection.execute(
                    "SELECT has_table_privilege(current_user, 'public.grounded_impact_reviews', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_reviews', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_reviews', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_reviews', 'DELETE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_meta', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_meta', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_meta', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_meta', 'DELETE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_retention_audit', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_retention_audit', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_retention_audit', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_retention_audit', 'DELETE'), "
                    "has_function_privilege(current_user, "
                    "'public.grounded_prune_impact_reviews(timestamp with time zone, integer)', 'EXECUTE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_holds', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_holds', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_holds', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_holds', 'DELETE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_hold_audit', 'SELECT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_hold_audit', 'INSERT'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_hold_audit', 'UPDATE'), "
                    "has_table_privilege(current_user, 'public.grounded_impact_review_hold_audit', 'DELETE'), "
                    "has_function_privilege(current_user, 'public.grounded_place_impact_review_hold(text, text, text)', 'EXECUTE'), "
                    "has_function_privilege(current_user, 'public.grounded_release_impact_review_hold(text, text, text)', 'EXECUTE'), "
                    "has_function_privilege(current_user, 'public.grounded_list_impact_review_hold_audit(integer, integer)', 'EXECUTE'), "
                    "has_function_privilege(current_user, 'public.grounded_list_impact_review_retention_audit(integer, integer)', 'EXECUTE')",
                ).fetchone()
                if (permissions is None or permissions[0] is not True or permissions[1] is not True
                        or any(permissions[index] is not False for index in (2, 3, 5, 6, 7, 8, 9, 10, 11))
                        or permissions[4] is not True or permissions[12] is not True
                        or permissions[13] is not True or any(permissions[index] is not False for index in range(14, 21))
                        or permissions[21] is not True or permissions[22] is not True or permissions[23] is not True
                        or permissions[24] is not True):
                    raise RuntimeError("PostgreSQL impact review runtime table privileges are too broad or incomplete.")
        except psycopg.Error as error:
            raise RuntimeError("PostgreSQL impact review schema is not ready; run the impact review migration command.") from error
        _SCHEMA_READY = True


def _connect(tenant_id: str) -> Any:
    import psycopg
    from psycopg.rows import dict_row

    tenant = _tenant_id(tenant_id)
    dsn = _dsn()
    _check_schema(dsn)
    try:
        connection = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        connection.execute("SELECT set_config('grounded.tenant_id', %s, false)", (tenant,))
        return connection
    except psycopg.Error as error:
        raise RuntimeError("PostgreSQL impact review store could not be opened.") from error


def store_impact_review(tenant_id: str, review: object) -> dict[str, Any]:
    """Validate and append one candidate-only review under the database tenant policy."""
    import psycopg

    validated = validate_impact_review(review)
    persisted = _dependency_artifact(validated)
    payload, digest = _canonical_review(persisted)
    tenant = _tenant_id(tenant_id)
    if len(payload.encode("utf-8")) > _MAX_REVIEW_BYTES:
        raise ValueError(f"Impact review dependency payload exceeds {_MAX_REVIEW_BYTES} bytes.")
    with _connect(tenant) as connection:
        try:
            with connection.transaction():
                connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (_ADVISORY_LOCK_NAMESPACE, tenant))
                existing = connection.execute(
                    "SELECT 1 FROM grounded_impact_reviews WHERE tenant_id = %s AND digest = %s",
                    (tenant, digest),
                ).fetchone()
                if existing is not None:
                    return {"digest": digest, "snapshot_id": persisted["snapshot_id"], "inserted": False}
                usage = connection.execute(
                    "SELECT review_count, payload_bytes FROM grounded_impact_review_meta WHERE tenant_id = %s",
                    (tenant,),
                ).fetchone()
                count, stored_bytes = (0, 0) if usage is None else (usage["review_count"], usage["payload_bytes"])
                if count >= _MAX_STORED_REVIEWS:
                    raise RuntimeError("Impact review store reached its total record limit; refusing additional writes.")
                if stored_bytes + len(payload.encode("utf-8")) > _MAX_STORED_BYTES:
                    raise RuntimeError("Impact review store reached its total payload limit; refusing additional writes.")
                connection.execute(
                    "INSERT INTO grounded_impact_reviews(tenant_id, digest, snapshot_id, payload) VALUES (%s, %s, %s, %s)",
                    (tenant, digest, persisted["snapshot_id"], payload),
                )
        except psycopg.Error as error:
            raise RuntimeError("Unable to write the PostgreSQL impact review store.") from error
    return {"digest": digest, "snapshot_id": persisted["snapshot_id"], "inserted": True}


def load_impact_reviews(tenant_id: str, snapshot_id: str, *, limit: int = _MAX_REVIEWS) -> list[dict[str, Any]]:
    """Load and integrity-check one tenant's dependency reviews for a snapshot."""
    import psycopg

    tenant = _tenant_id(tenant_id)
    if not isinstance(snapshot_id, str) or not 1 <= len(snapshot_id) <= 200:
        raise ValueError("Snapshot ID must be a nonempty string of at most 200 characters.")
    if type(limit) is not int or not 1 <= limit <= _MAX_REVIEWS:
        raise ValueError(f"Impact review limit must be an integer from 1 to {_MAX_REVIEWS}.")
    with _connect(tenant) as connection:
        try:
            usage = connection.execute(
                "SELECT COALESCE(SUM(octet_length(payload)), 0) AS payload_bytes FROM grounded_impact_reviews "
                "WHERE tenant_id = %s AND snapshot_id = %s",
                (tenant, snapshot_id),
            ).fetchone()
            if usage is not None and usage["payload_bytes"] > _MAX_LOADED_BYTES:
                raise ValueError("Impact review store exceeds the read-size limit; refusing a partial impact comparison.")
            rows = connection.execute(
                "SELECT digest, payload FROM grounded_impact_reviews WHERE tenant_id = %s AND snapshot_id = %s "
                "ORDER BY recorded_at, digest LIMIT %s",
                (tenant, snapshot_id, limit + 1),
            ).fetchall()
        except psycopg.Error as error:
            raise RuntimeError("Unable to read the PostgreSQL impact review store.") from error
    if len(rows) > limit:
        raise ValueError("Impact review store exceeds the per-snapshot limit; refusing a partial impact comparison.")
    reviews: list[dict[str, Any]] = []
    for row in rows:
        try:
            payload = row["payload"]
            if not isinstance(payload, str):
                raise ValueError("payload is not text")
            decoded = json.loads(payload, object_pairs_hook=_reject_duplicate_keys)
            validated = validate_impact_review(decoded)
            _, actual_digest = _canonical_review(validated)
        except (ValueError, TypeError) as error:
            raise ValueError("Impact review store contains an invalid review artifact.") from error
        if actual_digest != row["digest"] or validated["snapshot_id"] != snapshot_id:
            raise ValueError("Impact review store integrity check failed.")
        reviews.append(validated)
    return reviews


def delete_impact_reviews_before(tenant_id: str, cutoff: datetime, *, limit: int = 1000) -> int:
    """Delete one bounded page for a tenant through the audited database function."""
    import psycopg

    tenant = _tenant_id(tenant_id)
    if not isinstance(cutoff, datetime) or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("Retention cutoff must be a timezone-aware datetime.")
    cutoff_utc = cutoff.astimezone(timezone.utc)
    if cutoff_utc >= datetime.now(timezone.utc):
        raise ValueError("Retention cutoff must be in the past.")
    if type(limit) is not int or not 1 <= limit <= 10_000:
        raise ValueError("Retention deletion limit must be an integer from 1 to 10000.")
    with _connect(tenant) as connection:
        try:
            with connection.transaction():
                result = connection.execute(
                    "SELECT public.grounded_prune_impact_reviews(%s, %s) AS deleted",
                    (cutoff_utc, limit),
                ).fetchone()
                if result is None:
                    raise RuntimeError("PostgreSQL retention function returned no result.")
                return int(result["deleted"])
        except psycopg.Error as error:
            raise RuntimeError("Unable to apply PostgreSQL impact-review retention.") from error


def list_impact_review_holds(tenant_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """List a bounded page of active holds under tenant row-level security."""
    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Hold listing limit or offset is outside the supported range.")
    with _connect(_tenant_id(tenant_id)) as connection:
        rows = connection.execute(
            "SELECT digest, reason, placed_by AS actor, placed_at AS occurred_at "
            "FROM grounded_impact_review_holds ORDER BY placed_at, digest LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
        return [{**row, "held": True} for row in rows]


def list_impact_review_hold_audit(tenant_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Read hold history through a tenant-context security-definer function."""
    import psycopg

    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Hold audit listing limit or offset is outside the supported range.")
    try:
        with _connect(_tenant_id(tenant_id)) as connection:
            rows = connection.execute(
                "SELECT * FROM public.grounded_list_impact_review_hold_audit(%s, %s)", (limit, offset)
            ).fetchall()
            return list(rows)
    except psycopg.Error as error:
        raise RuntimeError("Unable to read PostgreSQL impact review hold audit events.") from error


def list_impact_review_retention_audit(tenant_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Read deletion events through a tenant-context security-definer function."""
    import psycopg

    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Retention audit listing limit or offset is outside the supported range.")
    try:
        with _connect(_tenant_id(tenant_id)) as connection:
            rows = connection.execute(
                "SELECT * FROM public.grounded_list_impact_review_retention_audit(%s, %s)", (limit, offset)
            ).fetchall()
            return list(rows)
    except psycopg.Error as error:
        raise RuntimeError("Unable to read PostgreSQL impact review retention audit entries.") from error


def _mutate_impact_review_hold(tenant_id: str, digest: str, reason: str, actor: str, *, release: bool) -> dict[str, Any]:
    import psycopg

    tenant = _tenant_id(tenant_id)
    digest, reason, actor = _hold_digest(digest), _hold_reason(reason), _hold_actor(actor)
    function = "grounded_release_impact_review_hold" if release else "grounded_place_impact_review_hold"
    try:
        with _connect(tenant) as connection:
            with connection.transaction():
                result = connection.execute(
                    f"SELECT held, reason, actor, occurred_at, changed FROM public.{function}(%s, %s, %s)",
                    (digest, reason, actor),
                ).fetchone()
                if result is None:
                    raise RuntimeError("PostgreSQL legal hold function returned no result.")
                return {"digest": digest, **result}
    except psycopg.Error as error:
        raise RuntimeError("Unable to update the PostgreSQL impact review legal hold.") from error


def place_impact_review_hold(tenant_id: str, digest: str, reason: str, actor: str) -> dict[str, Any]:
    """Place a tenant legal hold using the restricted security-definer function."""
    return _mutate_impact_review_hold(tenant_id, digest, reason, actor, release=False)


def release_impact_review_hold(tenant_id: str, digest: str, reason: str, actor: str) -> dict[str, Any]:
    """Release a tenant legal hold using the restricted security-definer function."""
    return _mutate_impact_review_hold(tenant_id, digest, reason, actor, release=True)


def reset_schema_cache_for_tests() -> None:
    """Clear process-local schema readiness state for integration test isolation."""
    global _SCHEMA_READY
    with _SCHEMA_LOCK:
        _SCHEMA_READY = False


def main() -> None:
    """Apply the PostgreSQL impact review schema as an explicit deployment step."""
    parser = argparse.ArgumentParser(description="Manage the PostgreSQL impact review schema.")
    parser.add_argument("command", choices=("migrate",))
    parser.parse_args()
    migration_dsn = _dsn(migration=True)
    runtime_role = os.environ.get("GROUNDED_IMPACT_REVIEW_RUNTIME_DATABASE_ROLE", "").strip()
    if not _ROLE_PATTERN.fullmatch(runtime_role):
        parser.error("GROUNDED_IMPACT_REVIEW_RUNTIME_DATABASE_ROLE must be a valid configured role name.")
    import psycopg
    from psycopg import sql

    try:
        with psycopg.connect(migration_dsn) as connection:
            with connection.transaction():
                migrator = connection.execute(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles "
                    "WHERE rolname = current_user",
                ).fetchone()
                if migrator is None or any(migrator[index] for index in range(4)):
                    raise RuntimeError("Impact review migrations must run as a dedicated non-elevated role.")
                elevated_migrator_membership = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_roles elevated WHERE (elevated.rolsuper OR elevated.rolbypassrls) "
                    "AND pg_has_role(current_user, elevated.rolname, 'MEMBER'))",
                ).fetchone()
                if elevated_migrator_membership is None or elevated_migrator_membership[0]:
                    raise RuntimeError("Impact review migrator must not inherit or assume a superuser or RLS-bypass role.")
                encoding = connection.execute(
                    "SELECT pg_encoding_to_char(encoding) FROM pg_database WHERE datname = current_database()",
                ).fetchone()
                if encoding is None or encoding[0] != "UTF8":
                    raise RuntimeError("PostgreSQL impact review database must use UTF8 encoding.")
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (_ADVISORY_LOCK_NAMESPACE,))
                for statement in _SCHEMA:
                    connection.execute(statement)
                role = connection.execute(
                    "SELECT rolsuper, rolbypassrls, rolname = current_user, "
                    "pg_has_role(rolname, current_user, 'MEMBER') FROM pg_roles WHERE rolname = %s",
                    (runtime_role,),
                ).fetchone()
                if role is None or role[0] or role[1] or role[2] or role[3]:
                    raise RuntimeError("Impact review runtime role must be separate from the migrator and have no superuser, owner, or RLS bypass privileges.")
                elevated_membership = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_roles elevated WHERE (elevated.rolsuper OR elevated.rolbypassrls) "
                    "AND pg_has_role(%s, elevated.rolname, 'MEMBER'))",
                    (runtime_role,),
                ).fetchone()
                if elevated_membership is None or elevated_membership[0]:
                    raise RuntimeError("Impact review runtime role must not inherit or assume a superuser or RLS-bypass role.")
                owners = connection.execute(
                    "SELECT tableowner FROM pg_tables WHERE schemaname = 'public' "
                    "AND tablename IN ('grounded_impact_reviews', 'grounded_impact_review_meta', "
                    "'grounded_impact_review_retention_audit', 'grounded_impact_review_holds', "
                    "'grounded_impact_review_hold_audit')",
                ).fetchall()
                if len(owners) != 5 or any(owner[0] == runtime_role for owner in owners):
                    raise RuntimeError("Impact review runtime role must not own the impact review tables.")
                connection.execute(
                    "REVOKE ALL ON grounded_impact_reviews, grounded_impact_review_meta, "
                    "grounded_impact_review_retention_audit, grounded_impact_review_holds, "
                    "grounded_impact_review_hold_audit FROM PUBLIC",
                )
                connection.execute(
                    sql.SQL("REVOKE ALL ON grounded_impact_reviews, grounded_impact_review_meta, "
                            "grounded_impact_review_retention_audit, grounded_impact_review_holds, "
                            "grounded_impact_review_hold_audit FROM {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    "REVOKE ALL ON FUNCTION grounded_prune_impact_reviews(TIMESTAMPTZ, INTEGER) FROM PUBLIC",
                )
                connection.execute(
                    sql.SQL("REVOKE ALL ON FUNCTION grounded_prune_impact_reviews(TIMESTAMPTZ, INTEGER) FROM {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute("REVOKE ALL ON FUNCTION grounded_place_impact_review_hold(TEXT, TEXT, TEXT) FROM PUBLIC")
                connection.execute("REVOKE ALL ON FUNCTION grounded_release_impact_review_hold(TEXT, TEXT, TEXT) FROM PUBLIC")
                connection.execute("REVOKE ALL ON FUNCTION grounded_list_impact_review_hold_audit(INTEGER, INTEGER) FROM PUBLIC")
                connection.execute("REVOKE ALL ON FUNCTION grounded_list_impact_review_retention_audit(INTEGER, INTEGER) FROM PUBLIC")
                connection.execute(
                    sql.SQL("REVOKE ALL ON FUNCTION grounded_place_impact_review_hold(TEXT, TEXT, TEXT), "
                            "grounded_release_impact_review_hold(TEXT, TEXT, TEXT), "
                            "grounded_list_impact_review_hold_audit(INTEGER, INTEGER), "
                            "grounded_list_impact_review_retention_audit(INTEGER, INTEGER) FROM {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                connection.execute(
                    sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT SELECT, INSERT ON grounded_impact_reviews TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT SELECT ON grounded_impact_review_meta TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT SELECT ON grounded_impact_review_holds TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT EXECUTE ON FUNCTION grounded_prune_impact_reviews(TIMESTAMPTZ, INTEGER) TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT EXECUTE ON FUNCTION grounded_place_impact_review_hold(TEXT, TEXT, TEXT), "
                            "grounded_release_impact_review_hold(TEXT, TEXT, TEXT), "
                            "grounded_list_impact_review_hold_audit(INTEGER, INTEGER), "
                            "grounded_list_impact_review_retention_audit(INTEGER, INTEGER) TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                connection.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA public TO {}")
                    .format(sql.Identifier(runtime_role)),
                )
                permissions = connection.execute(
                    "SELECT has_table_privilege(%s, 'public.grounded_impact_reviews', 'SELECT'), "
                    "has_table_privilege(%s, 'public.grounded_impact_reviews', 'INSERT'), "
                    "has_table_privilege(%s, 'public.grounded_impact_reviews', 'UPDATE'), "
                    "has_table_privilege(%s, 'public.grounded_impact_reviews', 'DELETE'), "
                    "has_table_privilege(%s, 'public.grounded_impact_review_meta', 'SELECT'), "
                    "has_table_privilege(%s, 'public.grounded_impact_review_meta', 'INSERT'), "
                    "has_table_privilege(%s, 'public.grounded_impact_review_meta', 'UPDATE'), "
                    "has_table_privilege(%s, 'public.grounded_impact_review_meta', 'DELETE')",
                    (runtime_role,) * 8,
                ).fetchone()
                if (permissions is None or permissions[0] is not True or permissions[1] is not True
                        or any(permissions[index] is not False for index in (2, 3, 5, 6, 7))
                        or permissions[4] is not True):
                    raise RuntimeError("Impact review runtime role has unsafe or incomplete table privileges.")
    except psycopg.Error as error:
        raise RuntimeError("The PostgreSQL impact review schema could not be initialized.") from error
    reset_schema_cache_for_tests()


if __name__ == "__main__":
    main()
