"""Optional S3-compatible transport for verified policy-store backups."""

from __future__ import annotations

from datetime import UTC, datetime
import os
import re
from hashlib import sha256
from importlib import import_module
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import urlsplit


_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_POLICY_SOURCE_SUFFIXES = frozenset({".txt", ".pdf", ".docx", ".html", ".htm"})
_MAX_POLICY_SOURCE_OBJECTS = 500
_MAX_POLICY_SOURCE_LISTED_KEYS = 1_000
_MAX_POLICY_SOURCE_OBJECT_BYTES = 67_108_864
_MAX_POLICY_SOURCE_TOTAL_BYTES = 536_870_912
_REQUIRE_OBJECT_LOCK_ENV = "GROUNDED_BACKUP_S3_REQUIRE_OBJECT_LOCK"
_WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{number}" for number in range(1, 10)), *(f"LPT{number}" for number in range(1, 10))}


def parse_s3_uri(uri: str, *, prefix: bool = False) -> tuple[str, str]:
    """Parse an s3:// URI without accepting credentials, query strings, or fragments."""
    parsed = urlsplit(uri)
    if (parsed.scheme != "s3" or not parsed.netloc or parsed.username or parsed.password
            or parsed.query or parsed.fragment or "\\" in parsed.path):
        raise ValueError("S3 location must be s3://bucket/key without credentials, query, or fragment.")
    key = parsed.path.lstrip("/")
    if not key or (not prefix and key.endswith("/")):
        raise ValueError("S3 location must include a non-empty object key or prefix.")
    return parsed.netloc, key


def _client() -> Any:
    try:
        boto3 = cast(Any, import_module("boto3"))
    except ImportError as error:
        raise RuntimeError("S3 backups require the optional 'backup' dependency. Reinstall with: pip install grounded-or-not[backup]") from error
    options: dict[str, str] = {}
    endpoint = os.environ.get("GROUNDED_BACKUP_S3_ENDPOINT_URL")
    region = os.environ.get("GROUNDED_BACKUP_S3_REGION")
    if endpoint:
        options["endpoint_url"] = endpoint
    if region:
        options["region_name"] = region
    return boto3.client("s3", **options)


def _verify_bucket_object_lock(client: Any, bucket: str) -> None:
    try:
        result = client.get_object_lock_configuration(Bucket=bucket).get("ObjectLockConfiguration", {})
    except Exception as error:
        raise RuntimeError(f"S3 bucket s3://{bucket} does not expose an Object Lock configuration.") from error
    rule = result.get("Rule", {}) if isinstance(result, dict) else {}
    retention = rule.get("DefaultRetention", {}) if isinstance(rule, dict) else {}
    duration = retention.get("Days", retention.get("Years")) if isinstance(retention, dict) else None
    if (not isinstance(result, dict) or result.get("ObjectLockEnabled") != "Enabled"
            or not isinstance(retention, dict) or retention.get("Mode") not in {"GOVERNANCE", "COMPLIANCE"}
            or type(duration) is not int or duration < 1):
        raise RuntimeError(f"S3 bucket s3://{bucket} needs Object Lock and a positive default retention period.")


def _verify_object_retention(client: Any, bucket: str, key: str) -> None:
    try:
        retention = client.get_object_retention(Bucket=bucket, Key=key).get("Retention", {})
    except Exception as error:
        raise RuntimeError(f"S3 object s3://{bucket}/{key} has no verifiable Object Lock retention.") from error
    mode = retention.get("Mode") if isinstance(retention, dict) else None
    retain_until = retention.get("RetainUntilDate") if isinstance(retention, dict) else None
    if (mode not in {"GOVERNANCE", "COMPLIANCE"} or not isinstance(retain_until, datetime)
            or retain_until.tzinfo is None or retain_until.astimezone(UTC) <= datetime.now(UTC)):
        raise RuntimeError(f"S3 object s3://{bucket}/{key} has no active Object Lock retention.")


def _upload_content_addressed_json(
    prefix_uri: str, object_name: str, digest: str, metadata_key: str, payload: bytes, label: str,
) -> str:
    bucket, prefix = parse_s3_uri(prefix_uri, prefix=True)
    if not _SHA256.fullmatch(digest):
        raise ValueError(f"{label} has an invalid content hash.")
    key = f"{prefix.rstrip('/') + '/' if prefix.rstrip('/') else ''}{object_name}-{digest[7:]}.json"
    client = _client()
    require_object_lock = os.environ.get(_REQUIRE_OBJECT_LOCK_ENV, "false").strip().lower()
    if require_object_lock not in {"true", "false"}:
        raise ValueError(f"{_REQUIRE_OBJECT_LOCK_ENV} must be true or false.")
    if require_object_lock == "true":
        _verify_bucket_object_lock(client, bucket)
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=payload,
            ContentType="application/json",
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
            Metadata={metadata_key: digest[7:]},
        )
    except Exception as error:
        # A retry of identical content is safe; conflicting content is never overwritten.
        response = getattr(error, "response", {})
        code = str(response.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
        if code not in {"409", "412"}:
            raise RuntimeError(f"Unable to upload {label.lower()} to s3://{bucket}/{key}: {error}") from error
        existing = client.get_object(Bucket=bucket, Key=key)["Body"].read(len(payload) + 1)
        if existing != payload:
            raise RuntimeError(f"Remote content-addressed {label.lower()} already exists with different contents.") from error
    if require_object_lock == "true":
        _verify_object_retention(client, bucket, key)
    return f"s3://{bucket}/{key}"


def upload_policy_backup(prefix_uri: str, backup: dict[str, Any], payload: bytes) -> str:
    """Store an immutable content-addressed backup and return its S3 URI."""
    backup_hash = backup.get("backup_hash")
    if not isinstance(backup_hash, str):
        raise ValueError("Policy backup has an invalid backup hash.")
    return _upload_content_addressed_json(prefix_uri, "policy-store", backup_hash, "backup-hash", payload, "Policy backup")


def upload_policy_anchor(prefix_uri: str, anchor: dict[str, Any], payload: bytes) -> str:
    """Store a content-addressed ledger anchor and return its S3 URI."""
    anchor_hash = anchor.get("anchor_hash")
    anchor_date = anchor.get("anchor_date")
    if not isinstance(anchor_hash, str) or not isinstance(anchor_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor_date):
        raise ValueError("Policy store anchor has an invalid hash or date.")
    return _upload_content_addressed_json(
        prefix_uri, f"policy-anchor-{anchor_date}", anchor_hash, "anchor-hash", payload, "Policy store anchor",
    )


def _upload_impact_review_audit_page(
    prefix_uri: str, result: dict[str, Any], payload: bytes, *, object_name: str, label: str,
) -> str:
    require_object_lock = os.environ.get(_REQUIRE_OBJECT_LOCK_ENV, "false").strip().lower()
    if require_object_lock != "true":
        raise ValueError(f"Set {_REQUIRE_OBJECT_LOCK_ENV}=true before exporting audit history to S3.")
    events = result.get("events")
    if not isinstance(events, list) or not events or result.get("count") != len(events):
        raise ValueError(f"{label} export must contain a nonempty validated event page.")
    digest = "sha256:" + sha256(payload).hexdigest()
    return _upload_content_addressed_json(
        prefix_uri, object_name, digest, "audit-sha256", payload, label,
    )


def upload_impact_review_hold_audit(prefix_uri: str, result: dict[str, Any], payload: bytes) -> str:
    """Store one hold-audit page as a content-addressed Object-Locked S3 object."""
    return _upload_impact_review_audit_page(
        prefix_uri, result, payload, object_name="impact-review-hold-audit", label="Impact review hold audit",
    )


def upload_impact_review_retention_audit(prefix_uri: str, result: dict[str, Any], payload: bytes) -> str:
    """Store one deletion-audit page as a content-addressed Object-Locked S3 object."""
    return _upload_impact_review_audit_page(
        prefix_uri, result, payload, object_name="impact-review-retention-audit", label="Impact review retention audit",
    )


def download_impact_review_audit(uri: str, *, max_bytes: int = 67_108_864) -> bytes:
    """Download and cryptographically verify one Object-Locked impact-review audit page."""
    bucket, key = parse_s3_uri(uri)
    match = re.search(r"impact-review-(?:hold|retention)-audit-([0-9a-f]{64})\.json$", key)
    if match is None:
        raise ValueError("S3 object key does not identify a content-addressed impact-review audit page.")
    try:
        client = _client()
        response = client.get_object(Bucket=bucket, Key=key)
        length = response.get("ContentLength")
        if isinstance(length, int) and length > max_bytes:
            raise ValueError(f"Remote impact-review audit page exceeds the {max_bytes}-byte download limit.")
        payload = response["Body"].read(max_bytes + 1)
        metadata = response.get("Metadata", {})
        _verify_object_retention(client, bucket, key)
    except ValueError:
        raise
    except Exception as error:
        raise RuntimeError(f"Unable to verify impact-review audit page at {uri}: {error}") from error
    if len(payload) > max_bytes:
        raise ValueError(f"Remote impact-review audit page exceeds the {max_bytes}-byte download limit.")
    expected_digest = match.group(1)
    if sha256(payload).hexdigest() != expected_digest:
        raise ValueError("S3 audit page content does not match its content-addressed object key.")
    if not isinstance(metadata, dict) or metadata.get("audit-sha256") != expected_digest:
        raise ValueError("S3 audit page metadata does not match its content hash.")
    return cast(bytes, payload)


def download_policy_backup(uri: str, *, max_bytes: int = 536_870_912, label: str = "Policy backup") -> bytes:
    """Download one policy artifact with an explicit size ceiling."""
    bucket, key = parse_s3_uri(uri)
    try:
        response = _client().get_object(Bucket=bucket, Key=key)
        length = response.get("ContentLength")
        if isinstance(length, int) and length > max_bytes:
            raise ValueError(f"Remote {label.lower()} exceeds the {max_bytes}-byte download limit.")
        payload = response["Body"].read(max_bytes + 1)
    except ValueError:
        raise
    except Exception as error:
        raise RuntimeError(f"Unable to download {label.lower()} from {uri}: {error}") from error
    if len(payload) > max_bytes:
        raise ValueError(f"Remote {label.lower()} exceeds the {max_bytes}-byte download limit.")
    return cast(bytes, payload)


def download_policy_sources(uri: str, destination: Path) -> dict[str, Any]:
    """Download a bounded S3 policy prefix into a fresh local staging directory."""
    bucket, requested_prefix = parse_s3_uri(uri, prefix=True)
    prefix = requested_prefix.rstrip("/") + "/"
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("S3 policy source staging directory must be empty.")
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)
    objects: list[dict[str, Any]] = []
    total_bytes = 0
    listed_keys = 0
    seen_keys: set[str] = set()
    try:
        client = _client()
        paginator = client.get_paginator("list_objects_v2")
        pages = paginator.paginate(
            Bucket=bucket,
            Prefix=prefix,
            PaginationConfig={"MaxItems": _MAX_POLICY_SOURCE_LISTED_KEYS + 1, "PageSize": 1_000},
        )
        for page in pages:
            for item in page.get("Contents", []):
                listed_keys += 1
                if listed_keys > _MAX_POLICY_SOURCE_LISTED_KEYS:
                    raise ValueError("S3 policy source prefix exceeds the 1000-listed-key limit.")
                key, size, etag = item.get("Key"), item.get("Size"), item.get("ETag")
                if not isinstance(key, str) or not key.startswith(prefix):
                    raise ValueError("S3 policy listing returned an invalid object key.")
                relative = key[len(prefix):]
                if not relative or relative.endswith("/"):
                    continue
                path = PurePosixPath(relative)
                invalid_parts = any(
                    not part or part in {".", ".."} or part.endswith((".", " ")) or
                    any(character in part for character in '<>:"|?*') or
                    part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
                    for part in path.parts
                )
                if (path.is_absolute() or path.as_posix() != relative or "\\" in relative or "\0" in relative
                        or len(path.parts) > 64 or invalid_parts or key in seen_keys):
                    raise ValueError("S3 policy object key is not a safe relative path.")
                seen_keys.add(key)
                if path.suffix.lower() not in _POLICY_SOURCE_SUFFIXES:
                    raise ValueError(f"Unsupported S3 policy source file type: {path.suffix or '(none)'}.")
                if type(size) is not int or size <= 0 or size > _MAX_POLICY_SOURCE_OBJECT_BYTES:
                    raise ValueError("S3 policy source object has an invalid size or exceeds the 64 MiB per-file limit.")
                if len(objects) >= _MAX_POLICY_SOURCE_OBJECTS:
                    raise ValueError("S3 policy source prefix exceeds the 500-file limit.")
                if total_bytes + size > _MAX_POLICY_SOURCE_TOTAL_BYTES:
                    raise ValueError("S3 policy source prefix exceeds the 512 MiB total download limit.")
                target = root.joinpath(*path.parts)
                if not target.resolve(strict=False).is_relative_to(root):
                    raise ValueError("S3 policy object key resolves outside the staging directory.")
                target.parent.mkdir(parents=True, exist_ok=True)
                response = client.get_object(Bucket=bucket, Key=key, IfMatch=etag) if isinstance(etag, str) else client.get_object(
                    Bucket=bucket, Key=key,
                )
                body = response.get("Body")
                response_size = response.get("ContentLength")
                if (body is None or type(response_size) is not int or response_size != size
                        or response_size > _MAX_POLICY_SOURCE_OBJECT_BYTES):
                    raise ValueError("S3 policy source changed or returned an invalid object size during download.")
                close = getattr(body, "close", None)
                try:
                    payload = body.read(_MAX_POLICY_SOURCE_OBJECT_BYTES + 1)
                finally:
                    if callable(close):
                        close()
                if len(payload) != size or len(payload) > _MAX_POLICY_SOURCE_OBJECT_BYTES:
                    raise ValueError("S3 policy source changed or exceeded its per-file download limit.")
                with target.open("xb") as output:
                    output.write(payload)
                objects.append({
                    "document_id": path.as_posix(),
                    "source_sha256": sha256(payload).hexdigest(),
                    "size_bytes": size,
                    "etag": etag if isinstance(etag, str) else None,
                })
                total_bytes += size
    except ValueError:
        raise
    except Exception as error:
        raise RuntimeError(f"Unable to download policy sources from {uri}: {error}") from error
    if not objects:
        raise ValueError("S3 policy source prefix contains no supported documents.")
    return {"type": "s3", "bucket": bucket, "prefix": prefix, "objects": objects}
