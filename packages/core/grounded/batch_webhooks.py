"""Secure configuration and HMAC delivery for tenant batch-completion hooks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import ssl
from stat import S_IMODE
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_TENANT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_SECRET = re.compile(r"[A-Za-z0-9._~-]{32,256}\Z")
_MAX_CONFIG_BYTES = 1024 * 1024
_MAX_EVENT_BYTES = 16 * 1024
_TIMEOUT_SECONDS = 5


class WebhookConfigurationError(RuntimeError):
    """The batch webhook configuration is invalid or unavailable."""


@dataclass(frozen=True)
class WebhookTarget:
    """An operator-provisioned destination and per-tenant signing key."""

    url: str
    secret: bytes


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON object key: {key!r}.")
        result[key] = value
    return result


def load_targets() -> dict[str, WebhookTarget]:
    """Load protected, operator-managed per-tenant webhook endpoints."""
    configured = os.environ.get("GROUNDED_BATCH_WEBHOOK_CONFIG_FILE", "").strip()
    if not configured:
        return {}
    path = Path(configured).expanduser()
    if not path.is_absolute() or path.is_symlink():
        raise WebhookConfigurationError(
            "GROUNDED_BATCH_WEBHOOK_CONFIG_FILE must be an absolute, non-symlink file path.",
        )
    try:
        metadata = path.stat()
        if not path.is_file() or metadata.st_size > _MAX_CONFIG_BYTES:
            raise WebhookConfigurationError("The batch webhook configuration file is invalid or too large.")
        if os.name != "nt" and S_IMODE(metadata.st_mode) & 0o027:
            raise WebhookConfigurationError("The batch webhook configuration file cannot be accessible to other users or writable by its group.")
        raw = path.read_text(encoding="utf-8")
        document = json.loads(raw, object_pairs_hook=_object_without_duplicate_keys)
    except WebhookConfigurationError:
        raise
    except (OSError, UnicodeError, ValueError) as error:
        raise WebhookConfigurationError("The batch webhook configuration file could not be read as strict JSON.") from error
    if (not isinstance(document, dict) or set(document) != {"version", "tenants"}
            or document.get("version") != 1 or not isinstance(document.get("tenants"), dict)):
        raise WebhookConfigurationError("The batch webhook configuration must contain version 1 and a tenants object.")
    targets: dict[str, WebhookTarget] = {}
    for tenant_id, entry in document["tenants"].items():
        if not isinstance(tenant_id, str) or not _TENANT_ID.fullmatch(tenant_id):
            raise WebhookConfigurationError("A batch webhook configuration contains an invalid tenant ID.")
        if (not isinstance(entry, dict) or set(entry) != {"url", "secret"}
                or not isinstance(entry.get("url"), str) or not isinstance(entry.get("secret"), str)):
            raise WebhookConfigurationError("Each batch webhook tenant entry must contain only a URL and signing secret.")
        url = entry["url"]
        secret = entry["secret"]
        try:
            parsed = urlsplit(url)
            _ = parsed.port
        except ValueError as error:
            raise WebhookConfigurationError("A batch webhook URL is invalid.") from error
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or len(url) > 2048):
            raise WebhookConfigurationError(
                "Batch webhook URLs must use HTTPS and cannot contain credentials, query strings, or fragments.",
            )
        if not _SECRET.fullmatch(secret):
            raise WebhookConfigurationError("Batch webhook signing secrets must contain 32–256 safe characters.")
        targets[tenant_id] = WebhookTarget(url=url, secret=secret.encode("ascii"))
    return targets


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request: Request, file_pointer: Any, code: int, message: str,
                         headers: Any, new_url: str) -> None:
        del request, file_pointer, code, message, headers, new_url
        return None


def deliver(payload: bytes, target: WebhookTarget, event_id: str, event_type: str) -> str | None:
    """Send one bounded event; return a low-cardinality failure code for retries."""
    if len(payload) > _MAX_EVENT_BYTES:
        return "event_too_large"
    timestamp = str(int(datetime.now(UTC).timestamp()))
    digest = hmac.new(target.secret, timestamp.encode("ascii") + b"." + payload, hashlib.sha256).hexdigest()
    request = Request(
        target.url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Grounded-or-Not-Webhooks/1",
            "X-Grounded-Event-ID": event_id,
            "X-Grounded-Event": event_type,
            "X-Grounded-Timestamp": timestamp,
            "X-Grounded-Signature": f"sha256={digest}",
        },
        method="POST",
    )
    opener = build_opener(_RejectRedirects)
    try:
        with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
            return None if 200 <= response.status < 300 else f"http_{response.status // 100}xx"
    except HTTPError as error:
        return f"http_{error.code // 100}xx"
    except (TimeoutError, socket.timeout):
        return "timeout"
    except (URLError, ssl.SSLError, OSError, ValueError):
        return "network_error"
