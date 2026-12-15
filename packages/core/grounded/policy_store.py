"""Local content-addressed policy history with a verifiable activation ledger."""

from datetime import UTC, date, datetime, time, timedelta
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, cast

import rfc8785
from filelock import FileLock
from jsonschema import Draft202012Validator, FormatChecker

from grounded.atomic_io import create_new_file_atomic, replace_file_atomic
from grounded.policy_signing import verify_publication
from grounded.serialization import load_json


_HASH_PATTERN = re.compile(r"^sha256:([0-9a-f]{64})$")
_EVENT_FIELDS = {
    "schema_version", "sequence", "action", "publication_hash", "previous_event_hash", "recorded_at", "event_hash",
}

_STORE_LOCK_TIMEOUT_ENV = "GROUNDED_POLICY_STORE_LOCK_TIMEOUT_SECONDS"
_DEFAULT_STORE_LOCK_TIMEOUT_SECONDS = 5.0
_MAX_STORE_LOCK_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True)
class PostgresPolicyStoreRoot:
    """Authenticated tenant context for the PostgreSQL policy store."""

    tenant_id: str


@lru_cache(maxsize=1)
def _policy_store_backup_schema() -> dict[str, Any]:
    value = json.loads(files("grounded").joinpath("policy-store-backup.schema.json").read_text(encoding="utf-8"))
    return cast(dict[str, Any], value)


@lru_cache(maxsize=1)
def _policy_store_anchor_schema() -> dict[str, Any]:
    value = json.loads(files("grounded").joinpath("policy-store-anchor.schema.json").read_text(encoding="utf-8"))
    return cast(dict[str, Any], value)


def _store_lock(root: Path) -> FileLock:
    raw_timeout = os.environ.get(_STORE_LOCK_TIMEOUT_ENV, str(_DEFAULT_STORE_LOCK_TIMEOUT_SECONDS))
    try:
        timeout = float(raw_timeout)
    except ValueError as error:
        raise ValueError(f"{_STORE_LOCK_TIMEOUT_ENV} must be a number between 0.1 and 300 seconds.") from error
    if not 0.1 <= timeout <= _MAX_STORE_LOCK_TIMEOUT_SECONDS:
        raise ValueError(f"{_STORE_LOCK_TIMEOUT_ENV} must be a number between 0.1 and 300 seconds.")
    return FileLock(str(root / ".grounded-policy-store.lock"), timeout=timeout)


def _publication_path(root: Path, publication_hash: str) -> Path:
    match = _HASH_PATTERN.fullmatch(publication_hash)
    if match is None:
        raise ValueError("Publication hash must be a lowercase SHA-256 identifier.")
    return root / "objects" / f"{match.group(1)}.json"


def _event_hash(event: dict[str, Any]) -> str:
    body = {key: value for key, value in event.items() if key != "event_hash"}
    return "sha256:" + sha256(rfc8785.dumps(body)).hexdigest()


def _utc_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be an ISO-8601 timestamp with a UTC offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{label} must be an ISO-8601 timestamp with a UTC offset.") from error
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(None):
        raise ValueError(f"{label} must be an ISO-8601 UTC timestamp.")
    return parsed.astimezone(UTC)


def _read_events(root: Path) -> list[dict[str, Any]]:
    directory = root / "events"
    if not directory.is_dir():
        raise FileNotFoundError(f"Policy store has no event ledger at {directory}.")
    paths = sorted(directory.glob("event_*.json"))
    events: list[dict[str, Any]] = []
    previous_hash: str | None = None
    previous_time: datetime | None = None
    for sequence, path in enumerate(paths, start=1):
        value = load_json(path.read_bytes())
        if not isinstance(value, dict) or set(value) != _EVENT_FIELDS:
            raise ValueError(f"Invalid policy event at {path.name}.")
        if (
            value["schema_version"] != "0.1" or type(value["sequence"]) is not int or value["sequence"] != sequence
            or not isinstance(value["action"], str) or value["action"] not in {"publish", "activate"}
            or value["previous_event_hash"] != previous_hash
            or not isinstance(value["recorded_at"], str)
        ):
            raise ValueError(f"Broken policy event sequence or chain at {path.name}.")
        try:
            recorded_at = _utc_timestamp(value["recorded_at"], "Policy event timestamp")
        except ValueError as error:
            raise ValueError(f"Invalid policy event timestamp at {path.name}.") from error
        if previous_time is not None and recorded_at <= previous_time:
            raise ValueError(f"Policy event timestamps must increase with sequence at {path.name}.")
        match = _HASH_PATTERN.fullmatch(value["publication_hash"]) if isinstance(value["publication_hash"], str) else None
        if match is None:
            raise ValueError(f"Invalid publication reference at {path.name}.")
        if not isinstance(value["event_hash"], str) or _event_hash(value) != value["event_hash"]:
            raise ValueError(f"Policy event integrity check failed at {path.name}.")
        expected_name = f"event_{sequence:020d}_{value['event_hash'][7:]}.json"
        if path.name != expected_name:
            raise ValueError(f"Policy event filename does not match its sequence and hash: {path.name}.")
        events.append(cast(dict[str, Any], value))
        previous_hash = value["event_hash"]
        previous_time = recorded_at
    return events


def _append_event(root: Path, events: list[dict[str, Any]], action: str, publication_hash: str) -> dict[str, Any]:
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
    event_path = root / "events" / f"event_{body['sequence']:020d}_{body['event_hash'][7:]}.json"
    create_new_file_atomic(event_path, (rfc8785.dumps(body) + b"\n"))
    return body


def _verify_referenced_publications(root: Path, events: list[dict[str, Any]], keyring: object) -> dict[str, dict[str, Any]]:
    verified: dict[str, dict[str, Any]] = {}
    for event in events:
        publication_hash = event["publication_hash"]
        if publication_hash in verified:
            continue
        path = _publication_path(root, publication_hash)
        if not path.is_file():
            raise ValueError(f"Policy event references missing publication {publication_hash}.")
        artifact = load_json(path.read_bytes())
        if not isinstance(artifact, dict):
            raise ValueError(f"Stored publication {publication_hash} is not a JSON object.")
        summary = verify_publication(artifact, keyring)
        if summary["publication_hash"] != publication_hash:
            raise ValueError(f"Stored publication does not match its content-addressed path {path.name}.")
        verified[publication_hash] = summary
    return verified


def _summary(root: Path, events: list[dict[str, Any]], verified: dict[str, dict[str, Any]]) -> dict[str, Any]:
    current_hash = events[-1]["publication_hash"] if events else None
    current = verified.get(current_hash) if current_hash is not None else None
    return {
        "schema_version": "0.1", "event_count": len(events), "publication_count": len(verified),
        "current_publication_hash": current_hash,
        "current_bundle_hash": current["bundle_hash"] if current else None,
        "current_snapshot_id": current["snapshot_id"] if current else None,
        "store": str(root),
    }


def _refresh_hot_cache(root: Path, events: list[dict[str, Any]]) -> bool:
    """Refresh rebuildable copies for the active and two prior distinct versions."""
    try:
        hot_directory = root / "hot"
        hot_directory.mkdir(exist_ok=True)
        recent: list[str] = []
        for event in reversed(events):
            publication_hash = event["publication_hash"]
            if publication_hash not in recent:
                recent.append(publication_hash)
            if len(recent) == 3:
                break
        names = ("current.json", "previous-1.json", "previous-2.json")
        for index, name in enumerate(names):
            destination = hot_directory / name
            if index < len(recent):
                source = _publication_path(root, recent[index])
                replace_file_atomic(destination, source.read_bytes())
            else:
                destination.unlink(missing_ok=True)
        return True
    except OSError:
        # The event ledger and immutable archive remain authoritative; hot files can be rebuilt.
        return False


def export_policy_store(root: Path | PostgresPolicyStoreRoot, keyring: object) -> dict[str, Any]:
    """Create a content-hashed backup of every publication object and ledger event."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import export_policy_store_postgres

        return export_policy_store_postgres(root, keyring)
    with _store_lock(root):
        events = _read_events(root)
        _verify_referenced_publications(root, events, keyring)
        objects: list[dict[str, Any]] = []
        object_directory = root / "objects"
        if object_directory.is_symlink() or not object_directory.is_dir():
            raise FileNotFoundError(f"Policy store has no publication archive at {object_directory}.")
        for path in sorted(object_directory.iterdir()):
            if (path.is_symlink() or not path.is_file() or path.suffix != ".json"
                    or not re.fullmatch(r"[0-9a-f]{64}\.json", path.name)):
                raise ValueError(f"Invalid policy publication object filename: {path.name}.")
            publication = load_json(path.read_bytes())
            if not isinstance(publication, dict):
                raise ValueError(f"Stored publication object {path.name} is not a JSON object.")
            verified = verify_publication(publication, keyring)
            if path.name != f"{verified['publication_hash'][7:]}.json":
                raise ValueError(f"Stored publication object does not match its content address: {path.name}.")
            objects.append({"publication_hash": verified["publication_hash"], "publication": publication})
        stored_hashes = {item["publication_hash"] for item in objects}
        if any(event["publication_hash"] not in stored_hashes for event in events):
            raise ValueError("Policy store backup is missing a publication referenced by its event ledger.")
        body: dict[str, Any] = {
            "schema_version": "0.1", "created_at": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "events": events, "publications": objects,
        }
        body["backup_hash"] = "sha256:" + sha256(rfc8785.dumps(body)).hexdigest()
        return body


def restore_policy_store(root: Path | PostgresPolicyStoreRoot, backup: object, keyring: object) -> dict[str, Any]:
    """Validate and atomically restore a complete policy-store backup to a new path."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import restore_policy_store_postgres

        return restore_policy_store_postgres(root, backup, keyring)
    errors = list(Draft202012Validator(
        _policy_store_backup_schema(), format_checker=FormatChecker(),
    ).iter_errors(backup))
    if errors:
        error = sorted(errors, key=lambda item: list(map(str, item.absolute_path)))[0]
        location = ".".join(map(str, error.absolute_path)) or "root"
        raise ValueError(f"Invalid policy store backup at {location}: {error.message}")
    if not isinstance(backup, dict):
        raise ValueError("Policy store backup must be a JSON object.")
    _utc_timestamp(backup["created_at"], "Backup creation timestamp")
    claimed_hash = backup["backup_hash"]
    if not isinstance(claimed_hash, str) or not _HASH_PATTERN.fullmatch(claimed_hash):
        raise ValueError("Policy store backup has an invalid content hash.")
    body = {key: value for key, value in backup.items() if key != "backup_hash"}
    if "sha256:" + sha256(rfc8785.dumps(body)).hexdigest() != claimed_hash:
        raise ValueError("Policy store backup content hash does not match its contents.")
    events = backup["events"]
    publications = backup["publications"]
    if not isinstance(events, list) or not isinstance(publications, list):
        raise ValueError("Policy store backup events and publications must be arrays.")
    verified_objects: dict[str, dict[str, Any]] = {}
    for index, record in enumerate(publications):
        if not isinstance(record, dict) or set(record) != {"publication_hash", "publication"}:
            raise ValueError(f"Policy store backup publication {index} has an invalid structure.")
        publication_hash = record["publication_hash"]
        publication = record["publication"]
        if not isinstance(publication, dict):
            raise ValueError(f"Policy store backup publication {index} must be an object.")
        verified = verify_publication(publication, keyring)
        if verified["publication_hash"] != publication_hash or publication_hash in verified_objects:
            raise ValueError(f"Policy store backup publication {index} has an invalid or duplicate content address.")
        verified_objects[publication_hash] = publication

    root.parent.mkdir(parents=True, exist_ok=True)
    lock_name = root.name or "store"
    lock_timeout = _store_lock(root).timeout
    with FileLock(str(root.parent / f".{lock_name}.restore.lock"), timeout=lock_timeout):
        if os.path.lexists(root):
            raise FileExistsError(f"Policy store restore destination already exists: {root}.")
        with tempfile.TemporaryDirectory(prefix=f".{lock_name}.restore-", dir=root.parent) as temporary:
            stage = Path(temporary) / "store"
            (stage / "objects").mkdir(parents=True)
            (stage / "events").mkdir()
            for publication_hash, publication in verified_objects.items():
                create_new_file_atomic(
                    _publication_path(stage, publication_hash), rfc8785.dumps(publication) + b"\n",
                )
            for event in events:
                if (not isinstance(event, dict) or set(event) != _EVENT_FIELDS
                        or type(event.get("sequence")) is not int or event["sequence"] < 1
                        or not isinstance(event.get("event_hash"), str)
                        or not _HASH_PATTERN.fullmatch(event["event_hash"])):
                    raise ValueError("Policy store backup contains an invalid ledger event.")
                event_path = stage / "events" / f"event_{event['sequence']:020d}_{event['event_hash'][7:]}.json"
                create_new_file_atomic(event_path, rfc8785.dumps(event) + b"\n")
            checked_events = _read_events(stage)
            referenced = _verify_referenced_publications(stage, checked_events, keyring)
            _refresh_hot_cache(stage, checked_events)
            if os.path.lexists(root):
                raise FileExistsError(f"Policy store restore destination appeared during restore: {root}.")
            os.rename(stage, root)
    return {
        "schema_version": "0.1", "restored": True, "backup_hash": claimed_hash,
        "event_count": len(checked_events), "publication_count": len(referenced), "store": str(root),
    }


def verify_policy_store_backup(backup: object, keyring: object) -> dict[str, Any]:
    """Run the full restore validation in a private temporary directory without activation."""
    with tempfile.TemporaryDirectory(prefix="grounded-policy-backup-check-") as temporary:
        result = restore_policy_store(Path(temporary) / "verified-store", backup, keyring)
    return {
        "schema_version": "0.1", "valid": True, "backup_hash": result["backup_hash"],
        "event_count": result["event_count"], "publication_count": result["publication_count"],
    }


def _anchor_for_date(root: Path, anchor_date: date, keyring: object) -> dict[str, Any]:
    if anchor_date >= datetime.now(UTC).date():
        raise ValueError("Policy store anchor date must be a completed UTC day.")
    events = _read_events(root)
    verified = _verify_referenced_publications(root, events, keyring)
    end_of_date = datetime.combine(anchor_date + timedelta(days=1), time.min, tzinfo=UTC)
    dated_events = [event for event in events if _utc_timestamp(event["recorded_at"], "Policy event timestamp") < end_of_date]
    if not dated_events:
        raise ValueError(f"Policy store has no verified ledger event on or before {anchor_date.isoformat()}.")
    event = dated_events[-1]
    body: dict[str, Any] = {
        "schema_version": "0.1", "anchor_date": anchor_date.isoformat(),
        "event_count": event["sequence"], "event_hash": event["event_hash"],
        "publication_count": len({item["publication_hash"] for item in dated_events}),
    }
    body["anchor_hash"] = "sha256:" + sha256(rfc8785.dumps(body)).hexdigest()
    # Keep signature verification as part of anchor creation, even though the
    # artifact itself contains only the ledger root and no policy content.
    if not verified:
        raise ValueError("Policy store anchor has no verified signed publications.")
    return body


def create_policy_store_anchor(root: Path | PostgresPolicyStoreRoot, anchor_date: date, keyring: object) -> dict[str, Any]:
    """Create a deterministic daily checkpoint suitable for external WORM storage."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import create_policy_store_anchor_postgres

        return create_policy_store_anchor_postgres(root, anchor_date, keyring)
    with _store_lock(root):
        return _anchor_for_date(root, anchor_date, keyring)


def verify_policy_store_anchor(root: Path | PostgresPolicyStoreRoot, anchor: object, keyring: object) -> dict[str, Any]:
    """Verify an externally retained daily anchor against the local event chain."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import verify_policy_store_anchor_postgres

        return verify_policy_store_anchor_postgres(root, anchor, keyring)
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
    digest = "sha256:" + sha256(rfc8785.dumps(body)).hexdigest()
    if digest != anchor["anchor_hash"]:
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
    with _store_lock(root):
        expected = _anchor_for_date(root, anchor_date, keyring)
    if expected != anchor:
        raise ValueError("Policy store does not match the externally retained daily anchor.")
    return {"schema_version": "0.1", "valid": True, "anchor_date": raw_date,
            "event_count": anchor["event_count"], "event_hash": anchor["event_hash"],
            "anchor_hash": anchor["anchor_hash"]}


def install_publication(root: Path | PostgresPolicyStoreRoot, artifact: dict[str, Any], keyring: object) -> dict[str, Any]:
    """Verify and immutably install a signed publication, activating it locally."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import install_publication_postgres

        return install_publication_postgres(root, artifact, keyring)
    summary = verify_publication(artifact, keyring)
    root.mkdir(parents=True, exist_ok=True)
    (root / "objects").mkdir(exist_ok=True)
    (root / "events").mkdir(exist_ok=True)
    with _store_lock(root):
        events = _read_events(root)
        destination = _publication_path(root, summary["publication_hash"])
        if destination.exists():
            stored = load_json(destination.read_bytes())
            existing = verify_publication(stored, keyring)
            if existing["publication_hash"] != summary["publication_hash"]:
                raise ValueError("Existing publication object does not match its content address.")
        else:
            create_new_file_atomic(destination, (rfc8785.dumps(artifact) + b"\n"))
        if events and events[-1]["publication_hash"] == summary["publication_hash"]:
            verified = _verify_referenced_publications(root, events, keyring)
            hot_ready = _refresh_hot_cache(root, events)
            return {**_summary(root, events, verified), "action": "unchanged", "hot_cache_refreshed": hot_ready}
        prior_ids = {event["publication_hash"] for event in events}
        action = "activate" if summary["publication_hash"] in prior_ids else "publish"
        event = _append_event(root, events, action, summary["publication_hash"])
        updated = [*events, event]
        verified = {**_verify_referenced_publications(root, events, keyring), summary["publication_hash"]: summary}
        hot_ready = _refresh_hot_cache(root, updated)
        return {**_summary(root, updated, verified), "action": action, "event_hash": event["event_hash"],
                "hot_cache_refreshed": hot_ready}


def activate_publication(root: Path | PostgresPolicyStoreRoot, publication_hash: str, keyring: object) -> dict[str, Any]:
    """Activate a previously installed publication, recording a rollback event."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import activate_publication_postgres

        return activate_publication_postgres(root, publication_hash, keyring)
    root.mkdir(parents=True, exist_ok=True)
    with _store_lock(root):
        events = _read_events(root)
        known = {event["publication_hash"] for event in events}
        if publication_hash not in known:
            raise ValueError(f"Publication {publication_hash} is not in this policy store.")
        path = _publication_path(root, publication_hash)
        artifact = load_json(path.read_bytes())
        if not isinstance(artifact, dict):
            raise ValueError("Stored publication is not a JSON object.")
        summary = verify_publication(artifact, keyring)
        if events[-1]["publication_hash"] == publication_hash:
            verified = _verify_referenced_publications(root, events, keyring)
            hot_ready = _refresh_hot_cache(root, events)
            return {**_summary(root, events, verified), "action": "unchanged", "hot_cache_refreshed": hot_ready}
        event = _append_event(root, events, "activate", publication_hash)
        updated = [*events, event]
        verified = _verify_referenced_publications(root, updated, keyring)
        hot_ready = _refresh_hot_cache(root, updated)
        return {**_summary(root, updated, verified), "action": "activate", "event_hash": event["event_hash"],
                "activated_publication_hash": summary["publication_hash"], "hot_cache_refreshed": hot_ready}


def inspect_policy_store(root: Path | PostgresPolicyStoreRoot, keyring: object) -> dict[str, Any]:
    """Verify the event hash chain and every publication referenced by it."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import inspect_policy_store_postgres

        return inspect_policy_store_postgres(root, keyring)
    with _store_lock(root):
        events = _read_events(root)
        verified = _verify_referenced_publications(root, events, keyring)
        hot_ready = _refresh_hot_cache(root, events)
        return {**_summary(root, events, verified), "valid": True, "hot_cache_refreshed": hot_ready,
                "events": [{"sequence": event["sequence"], "action": event["action"],
                            "publication_hash": event["publication_hash"], "recorded_at": event["recorded_at"],
                            "event_hash": event["event_hash"]}
                           for event in events]}


def resolve_publication_at(root: Path | PostgresPolicyStoreRoot, timestamp: str, keyring: object) -> dict[str, Any]:
    """Resolve the publication activated at a historical UTC instant."""
    if isinstance(root, PostgresPolicyStoreRoot):
        from grounded.policy_store_postgres import resolve_publication_at_postgres

        return resolve_publication_at_postgres(root, timestamp, keyring)
    target = _utc_timestamp(timestamp, "Resolution timestamp")
    with _store_lock(root):
        events = _read_events(root)
        selected: dict[str, Any] | None = None
        for event in events:
            if _utc_timestamp(event["recorded_at"], "Policy event timestamp") > target:
                break
            selected = event
        if selected is None:
            raise ValueError("No policy publication was active at the requested timestamp.")
        verified = _verify_referenced_publications(root, events, keyring)
        publication_hash = selected["publication_hash"]
        artifact_path = _publication_path(root, publication_hash)
        artifact = load_json(artifact_path.read_bytes())
        if not isinstance(artifact, dict) or verified[publication_hash]["publication_hash"] != publication_hash:
            raise ValueError("Resolved policy publication failed integrity verification.")
        return {
            "schema_version": "0.1", "resolved_at": target.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "activation_event": {key: selected[key] for key in ("sequence", "action", "publication_hash", "recorded_at", "event_hash")},
            "publication": artifact,
        }
