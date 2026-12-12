"""Optional S3-compatible transport for verified policy-store backups."""

from __future__ import annotations

import os
import re
from importlib import import_module
from typing import Any, cast
from urllib.parse import urlsplit


_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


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


def upload_policy_backup(prefix_uri: str, backup: dict[str, Any], payload: bytes) -> str:
    """Store an immutable content-addressed object and return its S3 URI."""
    bucket, prefix = parse_s3_uri(prefix_uri, prefix=True)
    backup_hash = backup.get("backup_hash")
    if not isinstance(backup_hash, str) or not _SHA256.fullmatch(backup_hash):
        raise ValueError("Policy backup has an invalid backup hash.")
    key = f"{prefix.rstrip('/') + '/' if prefix.rstrip('/') else ''}policy-store-{backup_hash[7:]}.json"
    client = _client()
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=payload,
            ContentType="application/json",
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
            Metadata={"backup-hash": backup_hash[7:]},
        )
    except Exception as error:
        # A retry of the same content-addressed backup is safe. A conflicting
        # object at that address is treated as corruption, never overwritten.
        response = getattr(error, "response", {})
        code = str(response.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
        if code not in {"409", "412"}:
            raise RuntimeError(f"Unable to upload policy backup to s3://{bucket}/{key}: {error}") from error
        existing = client.get_object(Bucket=bucket, Key=key)["Body"].read(len(payload) + 1)
        if existing != payload:
            raise RuntimeError("Remote content-addressed backup already exists with different contents.") from error
    return f"s3://{bucket}/{key}"


def download_policy_backup(uri: str, *, max_bytes: int = 536_870_912) -> bytes:
    """Download one backup object with an explicit size ceiling."""
    bucket, key = parse_s3_uri(uri)
    try:
        response = _client().get_object(Bucket=bucket, Key=key)
        length = response.get("ContentLength")
        if isinstance(length, int) and length > max_bytes:
            raise ValueError(f"Remote policy backup exceeds the {max_bytes}-byte download limit.")
        payload = response["Body"].read(max_bytes + 1)
    except ValueError:
        raise
    except Exception as error:
        raise RuntimeError(f"Unable to download policy backup from {uri}: {error}") from error
    if len(payload) > max_bytes:
        raise ValueError(f"Remote policy backup exceeds the {max_bytes}-byte download limit.")
    return cast(bytes, payload)
