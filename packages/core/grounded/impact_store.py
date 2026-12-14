"""Append-only SQLite storage for local candidate impact-review artifacts."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sqlite3
from typing import Any

from grounded.impact_contract import validate_impact_review

_SCHEMA_VERSION = 3
_MAX_REVIEWS = 1000
_MAX_REVIEW_BYTES = 2_000_000
_MAX_LOADED_BYTES = 8_000_000
_MAX_STORED_REVIEWS = 100_000
_MAX_STORED_BYTES = 256_000_000


def _canonical_review(review: dict[str, Any]) -> tuple[str, str]:
    payload = json.dumps(review, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload_bytes = payload.encode("utf-8")
    if len(payload_bytes) > _MAX_REVIEW_BYTES:
        raise ValueError(f"Impact review dependency payload exceeds {_MAX_REVIEW_BYTES} bytes.")
    digest = "sha256:" + hashlib.sha256(payload_bytes).hexdigest()
    return payload, digest


def _dependency_artifact(review: dict[str, Any]) -> dict[str, Any]:
    """Persist only fields required by diff, omitting answer text and model evidence."""
    keys = ("schema_version", "snapshot_id", "diagnostics_truncated", "dependencies")
    return {key: review[key] for key in keys if key in review}


def _initialize(connection: sqlite3.Connection) -> None:
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version not in {0, 1, 2, _SCHEMA_VERSION}:
        raise RuntimeError("Impact review store uses an unsupported schema version.")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS impact_reviews (
            digest TEXT PRIMARY KEY CHECK(length(digest) = 71),
            snapshot_id TEXT NOT NULL CHECK(length(snapshot_id) BETWEEN 1 AND 200),
            recorded_at TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS impact_reviews_snapshot_idx
            ON impact_reviews(snapshot_id, recorded_at, digest);
        CREATE TRIGGER IF NOT EXISTS impact_reviews_no_update
            BEFORE UPDATE ON impact_reviews BEGIN
            SELECT RAISE(ABORT, 'impact review records are append-only');
        END;
        DROP TRIGGER IF EXISTS impact_reviews_no_delete;
        CREATE TRIGGER impact_reviews_no_delete
            BEFORE DELETE ON impact_reviews
            WHEN COALESCE(impact_retention_enabled(), 0) != 1 BEGIN
            SELECT RAISE(ABORT, 'impact review records are append-only');
        END;
        CREATE TABLE IF NOT EXISTS impact_review_retention_audit (
            event_id INTEGER PRIMARY KEY,
            digest TEXT NOT NULL,
            snapshot_id TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            deleted_at TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS impact_reviews_retention_audit
            AFTER DELETE ON impact_reviews BEGIN
            INSERT INTO impact_review_retention_audit(digest, snapshot_id, recorded_at, deleted_at)
                VALUES(OLD.digest, OLD.snapshot_id, OLD.recorded_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_retention_audit_no_update
            BEFORE UPDATE ON impact_review_retention_audit BEGIN
            SELECT RAISE(ABORT, 'retention audit records are append-only');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_retention_audit_guard_insert
            BEFORE INSERT ON impact_review_retention_audit
            WHEN COALESCE(impact_retention_enabled(), 0) != 1 BEGIN
            SELECT RAISE(ABORT, 'retention audit records are written only by retention');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_retention_audit_no_delete
            BEFORE DELETE ON impact_review_retention_audit BEGIN
            SELECT RAISE(ABORT, 'retention audit records are append-only');
        END;
        CREATE TABLE IF NOT EXISTS impact_review_holds (
            digest TEXT PRIMARY KEY REFERENCES impact_reviews(digest),
            reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),
            placed_by TEXT NOT NULL CHECK(length(placed_by) BETWEEN 1 AND 128),
            placed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS impact_review_hold_audit (
            event_id INTEGER PRIMARY KEY,
            digest TEXT NOT NULL,
            action TEXT NOT NULL CHECK(action IN ('placed', 'released')),
            reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 500),
            actor TEXT NOT NULL CHECK(length(actor) BETWEEN 1 AND 128),
            occurred_at TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS impact_review_holds_guard_insert
            BEFORE INSERT ON impact_review_holds
            WHEN COALESCE(impact_hold_mutation_enabled(), 0) != 1 BEGIN
            SELECT RAISE(ABORT, 'legal holds are written only by hold operations');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_holds_guard_delete
            BEFORE DELETE ON impact_review_holds
            WHEN COALESCE(impact_hold_mutation_enabled(), 0) != 1 BEGIN
            SELECT RAISE(ABORT, 'legal holds are removed only by hold operations');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_holds_no_update
            BEFORE UPDATE ON impact_review_holds BEGIN
            SELECT RAISE(ABORT, 'legal holds are replaced through release and placement');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_hold_audit_guard_insert
            BEFORE INSERT ON impact_review_hold_audit
            WHEN COALESCE(impact_hold_mutation_enabled(), 0) != 1 BEGIN
            SELECT RAISE(ABORT, 'hold audit records are written only by hold operations');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_hold_audit_no_update
            BEFORE UPDATE ON impact_review_hold_audit BEGIN
            SELECT RAISE(ABORT, 'hold audit records are append-only');
        END;
        CREATE TRIGGER IF NOT EXISTS impact_review_hold_audit_no_delete
            BEFORE DELETE ON impact_review_hold_audit BEGIN
            SELECT RAISE(ABORT, 'hold audit records are append-only');
        END;
        CREATE TABLE IF NOT EXISTS impact_store_meta (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            review_count INTEGER NOT NULL CHECK(review_count >= 0),
            payload_bytes INTEGER NOT NULL CHECK(payload_bytes >= 0)
        );
        INSERT OR IGNORE INTO impact_store_meta(singleton, review_count, payload_bytes)
            SELECT 1, COUNT(*), COALESCE(SUM(length(payload)), 0) FROM impact_reviews;
        CREATE TRIGGER IF NOT EXISTS impact_reviews_update_store_meta
            AFTER INSERT ON impact_reviews BEGIN
            UPDATE impact_store_meta SET review_count = review_count + 1,
                payload_bytes = payload_bytes + length(NEW.payload) WHERE singleton = 1;
        END;
        CREATE TRIGGER IF NOT EXISTS impact_reviews_delete_store_meta
            AFTER DELETE ON impact_reviews BEGIN
            UPDATE impact_store_meta SET review_count = review_count - 1,
                payload_bytes = payload_bytes - length(OLD.payload) WHERE singleton = 1;
        END;
        """
    )
    if version != _SCHEMA_VERSION:
        connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")


def delete_impact_reviews_before(database: Path, cutoff: datetime, *, limit: int = 10_000) -> int:
    """Delete one bounded page of tenant-local reviews, leaving immutable audit events."""
    if not isinstance(cutoff, datetime) or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("Retention cutoff must be a timezone-aware datetime.")
    cutoff_utc = cutoff.astimezone(timezone.utc)
    if cutoff_utc >= datetime.now(timezone.utc):
        raise ValueError("Retention cutoff must be in the past.")
    if type(limit) is not int or not 1 <= limit <= 10_000:
        raise ValueError("Retention deletion limit must be an integer from 1 to 10000.")
    cutoff_text = cutoff_utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
    path = database.expanduser().resolve()
    if not path.is_file():
        return 0
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Impact review store must not be accessible by group or other users.")
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.create_function("impact_retention_enabled", 0, lambda: 1, deterministic=True)
            connection.create_function("impact_hold_mutation_enabled", 0, lambda: 0, deterministic=True)
            _initialize(connection)
            connection.execute("BEGIN IMMEDIATE")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version != _SCHEMA_VERSION:
                raise ValueError("Impact review store has an unsupported schema version.")
            return connection.execute(
                "DELETE FROM impact_reviews WHERE digest IN ("
                "SELECT review.digest FROM impact_reviews AS review WHERE review.recorded_at <= ? "
                "AND NOT EXISTS (SELECT 1 FROM impact_review_holds AS hold WHERE hold.digest = review.digest) "
                "ORDER BY review.recorded_at, review.digest LIMIT ?) ",
                (cutoff_text, limit),
            ).rowcount
    except sqlite3.Error as error:
        raise RuntimeError("Unable to apply retention to the local impact review store.") from error


def _hold_reason(reason: str) -> str:
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 500:
        raise ValueError("Hold reason must contain 1 to 500 non-whitespace characters.")
    return reason.strip()


def _hold_actor(actor: str) -> str:
    if not isinstance(actor, str) or not actor.strip() or len(actor.strip()) > 128:
        raise ValueError("Hold actor must contain 1 to 128 non-whitespace characters.")
    return actor.strip()


def _hold_digest(digest: str) -> str:
    if not isinstance(digest, str) or len(digest) != 71 or not digest.startswith("sha256:"):
        raise ValueError("Impact review digest is invalid.")
    try:
        int(digest[7:], 16)
    except ValueError as error:
        raise ValueError("Impact review digest is invalid.") from error
    return digest


def place_impact_review_hold(database: Path, digest: str, reason: str, actor: str) -> dict[str, Any]:
    """Place an audited tenant-local hold on an existing review; repeated placement is idempotent."""
    digest, reason, actor = _hold_digest(digest), _hold_reason(reason), _hold_actor(actor)
    path = database.expanduser().resolve()
    if not path.is_file():
        raise ValueError("Impact review store does not exist or is not a file.")
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.create_function("impact_retention_enabled", 0, lambda: 0, deterministic=True)
            connection.create_function("impact_hold_mutation_enabled", 0, lambda: 1, deterministic=True)
            _initialize(connection)
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT reason, placed_by, placed_at FROM impact_review_holds WHERE digest = ?", (digest,)
            ).fetchone()
            if row is not None:
                return {"digest": digest, "held": True, "reason": row[0], "actor": row[1], "occurred_at": row[2], "changed": False}
            if connection.execute("SELECT 1 FROM impact_reviews WHERE digest = ?", (digest,)).fetchone() is None:
                raise ValueError("Impact review digest does not exist in this tenant store.")
            occurred_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            connection.execute(
                "INSERT INTO impact_review_holds(digest, reason, placed_by, placed_at) VALUES(?, ?, ?, ?)",
                (digest, reason, actor, occurred_at),
            )
            connection.execute(
                "INSERT INTO impact_review_hold_audit(digest, action, reason, actor, occurred_at) VALUES(?, 'placed', ?, ?, ?)",
                (digest, reason, actor, occurred_at),
            )
            return {"digest": digest, "held": True, "reason": reason, "actor": actor, "occurred_at": occurred_at, "changed": True}
    except sqlite3.Error as error:
        raise RuntimeError("Unable to place the impact review legal hold.") from error


def release_impact_review_hold(database: Path, digest: str, reason: str, actor: str) -> dict[str, Any]:
    """Release an active hold with a durable append-only audit event."""
    digest, reason, actor = _hold_digest(digest), _hold_reason(reason), _hold_actor(actor)
    path = database.expanduser().resolve()
    if not path.is_file():
        raise ValueError("Impact review store does not exist or is not a file.")
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.create_function("impact_retention_enabled", 0, lambda: 0, deterministic=True)
            connection.create_function("impact_hold_mutation_enabled", 0, lambda: 1, deterministic=True)
            _initialize(connection)
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT 1 FROM impact_review_holds WHERE digest = ?", (digest,)).fetchone()
            if row is None:
                raise ValueError("Impact review digest has no active legal hold.")
            occurred_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            connection.execute(
                "INSERT INTO impact_review_hold_audit(digest, action, reason, actor, occurred_at) VALUES(?, 'released', ?, ?, ?)",
                (digest, reason, actor, occurred_at),
            )
            connection.execute("DELETE FROM impact_review_holds WHERE digest = ?", (digest,))
            return {"digest": digest, "held": False, "reason": reason, "actor": actor, "occurred_at": occurred_at, "changed": True}
    except sqlite3.Error as error:
        raise RuntimeError("Unable to release the impact review legal hold.") from error


def list_impact_review_holds(database: Path, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Return a bounded, stable page of active legal holds."""
    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Hold listing limit or offset is outside the supported range.")
    path = database.expanduser().resolve()
    if not path.is_file():
        return []
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.create_function("impact_retention_enabled", 0, lambda: 0, deterministic=True)
            connection.create_function("impact_hold_mutation_enabled", 0, lambda: 0, deterministic=True)
            _initialize(connection)
            rows = connection.execute(
                "SELECT digest, reason, placed_by AS actor, placed_at AS occurred_at FROM impact_review_holds "
                "ORDER BY placed_at, digest LIMIT ? OFFSET ?", (limit, offset),
            ).fetchall()
            return [dict(row) | {"held": True} for row in rows]
    except sqlite3.Error as error:
        raise RuntimeError("Unable to list impact review legal holds.") from error


def list_impact_review_hold_audit(database: Path, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Return a bounded page of immutable tenant-local legal hold events."""
    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Hold audit listing limit or offset is outside the supported range.")
    path = database.expanduser().resolve()
    if not path.is_file():
        return []
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Impact review store must not be accessible by group or other users.")
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.create_function("impact_retention_enabled", 0, lambda: 0, deterministic=True)
            connection.create_function("impact_hold_mutation_enabled", 0, lambda: 0, deterministic=True)
            _initialize(connection)
            rows = connection.execute(
                "SELECT digest, action, reason, actor, occurred_at FROM impact_review_hold_audit "
                "ORDER BY event_id DESC LIMIT ? OFFSET ?", (limit, offset),
            ).fetchall()
            return [dict(row) for row in rows]
    except sqlite3.Error as error:
        raise RuntimeError("Unable to list impact review legal hold audit events.") from error


def list_impact_review_retention_audit(database: Path, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Return a bounded page of immutable per-record deletion audit entries."""
    if type(limit) is not int or not 1 <= limit <= 1000 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError("Retention audit listing limit or offset is outside the supported range.")
    path = database.expanduser().resolve()
    if not path.is_file():
        return []
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Impact review store must not be accessible by group or other users.")
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.create_function("impact_retention_enabled", 0, lambda: 0, deterministic=True)
            connection.create_function("impact_hold_mutation_enabled", 0, lambda: 0, deterministic=True)
            _initialize(connection)
            rows = connection.execute(
                "SELECT digest, snapshot_id, recorded_at, deleted_at FROM impact_review_retention_audit "
                "ORDER BY event_id DESC LIMIT ? OFFSET ?", (limit, offset),
            ).fetchall()
            return [dict(row) for row in rows]
    except sqlite3.Error as error:
        raise RuntimeError("Unable to list impact review retention audit entries.") from error


def store_impact_review(database: Path, review: object) -> dict[str, Any]:
    """Validate and append one immutable candidate review, deduplicating exact content."""
    validated = validate_impact_review(review)
    persisted = _dependency_artifact(validated)
    payload, digest = _canonical_review(persisted)
    path = database.expanduser().resolve()
    if path.exists() and not path.is_file():
        raise ValueError("Impact review store path must be a file.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if not path.is_file():
            raise ValueError("Impact review store path must be a regular file.")
        if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ValueError("Impact review store must not be accessible by group or other users.")
    else:
        os.close(descriptor)
    recorded_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    try:
        with sqlite3.connect(path, timeout=30) as connection:
            connection.execute("PRAGMA busy_timeout = 30000")
            _initialize(connection)
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT 1 FROM impact_reviews WHERE digest = ?", (digest,)).fetchone()
            if existing is not None:
                return {"digest": digest, "snapshot_id": persisted["snapshot_id"], "inserted": False}
            count, stored_bytes = connection.execute(
                "SELECT review_count, payload_bytes FROM impact_store_meta WHERE singleton = 1"
            ).fetchone()
            if count >= _MAX_STORED_REVIEWS:
                raise RuntimeError("Impact review store reached its total record limit; refusing additional writes.")
            if stored_bytes + len(payload.encode("utf-8")) > _MAX_STORED_BYTES:
                raise RuntimeError("Impact review store reached its total payload limit; refusing additional writes.")
            inserted = connection.execute(
                "INSERT OR IGNORE INTO impact_reviews(digest, snapshot_id, recorded_at, payload) VALUES(?, ?, ?, ?)",
                (digest, persisted["snapshot_id"], recorded_at, payload),
            ).rowcount == 1
    except sqlite3.Error as error:
        raise RuntimeError("Unable to write the local impact review store.") from error
    return {"digest": digest, "snapshot_id": persisted["snapshot_id"], "inserted": inserted}


def load_impact_reviews(database: Path, snapshot_id: str, *, limit: int = _MAX_REVIEWS) -> list[dict[str, Any]]:
    """Load and integrity-check candidate reviews for one snapshot identity."""
    if not isinstance(snapshot_id, str) or not snapshot_id or len(snapshot_id) > 200:
        raise ValueError("Snapshot ID must be a nonempty string of at most 200 characters.")
    if type(limit) is not int or not 1 <= limit <= _MAX_REVIEWS:
        raise ValueError(f"Impact review limit must be an integer from 1 to {_MAX_REVIEWS}.")
    path = database.expanduser().resolve()
    if not path.is_file():
        raise ValueError("Impact review store does not exist or is not a file.")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("Impact review store must not be accessible by group or other users.")
    uri = path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True, timeout=30) as connection:
            connection.execute("PRAGMA busy_timeout = 30000")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version not in {1, 2, _SCHEMA_VERSION}:
                raise ValueError("Impact review store has an unsupported schema version.")
            payload_bytes = int(connection.execute(
                "SELECT COALESCE(SUM(length(payload)), 0) FROM impact_reviews WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()[0])
            if payload_bytes > _MAX_LOADED_BYTES:
                raise ValueError("Impact review store exceeds the read-size limit; refusing a partial impact comparison.")
            rows = connection.execute(
                "SELECT digest, payload FROM impact_reviews WHERE snapshot_id = ? "
                "ORDER BY recorded_at, digest LIMIT ?",
                (snapshot_id, limit + 1),
            ).fetchall()
    except sqlite3.Error as error:
        raise RuntimeError("Unable to read the local impact review store.") from error
    if len(rows) > limit:
        raise ValueError("Impact review store exceeds the per-snapshot limit; refusing a partial impact comparison.")
    reviews: list[dict[str, Any]] = []
    for digest, payload in rows:
        if not isinstance(payload, str):
            raise ValueError("Impact review store contains a malformed payload.")
        try:
            review = json.loads(payload, object_pairs_hook=_reject_duplicate_keys)
            validated = validate_impact_review(review)
            _, actual_digest = _canonical_review(validated)
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            raise ValueError("Impact review store contains an invalid review artifact.") from error
        if actual_digest != digest or validated["snapshot_id"] != snapshot_id:
            raise ValueError("Impact review store integrity check failed.")
        reviews.append(validated)
    return reviews


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Impact review store contains duplicate JSON keys.")
        result[key] = value
    return result
