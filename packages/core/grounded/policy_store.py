"""Local content-addressed policy history with a verifiable activation ledger."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
import re
from typing import Any, cast

import rfc8785
from filelock import FileLock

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


def install_publication(root: Path, artifact: dict[str, Any], keyring: object) -> dict[str, Any]:
    """Verify and immutably install a signed publication, activating it locally."""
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


def activate_publication(root: Path, publication_hash: str, keyring: object) -> dict[str, Any]:
    """Activate a previously installed publication, recording a rollback event."""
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


def inspect_policy_store(root: Path, keyring: object) -> dict[str, Any]:
    """Verify the event hash chain and every publication referenced by it."""
    with _store_lock(root):
        events = _read_events(root)
        verified = _verify_referenced_publications(root, events, keyring)
        hot_ready = _refresh_hot_cache(root, events)
        return {**_summary(root, events, verified), "valid": True, "hot_cache_refreshed": hot_ready,
                "events": [{"sequence": event["sequence"], "action": event["action"],
                            "publication_hash": event["publication_hash"], "recorded_at": event["recorded_at"],
                            "event_hash": event["event_hash"]}
                           for event in events]}


def resolve_publication_at(root: Path, timestamp: str, keyring: object) -> dict[str, Any]:
    """Resolve the publication activated at a historical UTC instant."""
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
