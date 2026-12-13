"""Bounded, read-only ingestion for published Intercom Help Center articles."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from importlib import import_module
import json
from pathlib import Path
import re
import time
from typing import Any, cast


_BEARER_TOKEN = re.compile(r"^[A-Za-z0-9\-._~+/]+=*$")
_ARTICLE_ID = re.compile(r"^[0-9]{1,64}$")
_API_VERSION = "2.18"
_MAX_ARTICLES = 500
_MAX_LISTED_ARTICLES = 2_000
_MAX_ARTICLE_BYTES = 67_108_864
_MAX_TOTAL_BYTES = 536_870_912
_MAX_PAGE_BYTES = 16_777_216
_PAGE_SIZE = 250
_MAX_PAGES = 9  # The final partial page must be observed before accepting a complete listing.
_MAX_UNIX_TIMESTAMP = 253_402_300_799  # 9999-12-31T23:59:59Z


def download_intercom_articles(
    access_token: str,
    destination: Path,
) -> dict[str, Any]:
    """Download published Intercom articles and record source-level provenance."""
    if not isinstance(access_token, str) or not _BEARER_TOKEN.fullmatch(access_token):
        raise ValueError("A valid Intercom bearer access token is required.")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Intercom staging directory must be empty.")
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)

    try:
        httpx = cast(Any, import_module("httpx"))
    except ImportError as error:
        raise RuntimeError(
            "Intercom ingestion requires the optional 'connectors' dependency. "
            "Install grounded-or-not[connectors].",
        ) from error

    endpoint = "https://api.intercom.io/articles"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "Intercom-Version": _API_VERSION,
    }
    objects: list[dict[str, Any]] = []
    listed = 0
    total_bytes = 0
    reported_total_count: int | None = None
    reported_total_pages: int | None = None

    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        for page_number in range(1, _MAX_PAGES + 1):
            payload = _read_page(client, endpoint, headers, {"page": page_number, "per_page": _PAGE_SIZE})
            try:
                page = json.loads(payload)
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValueError("Intercom returned an invalid articles page.") from error
            if not isinstance(page, dict) or not isinstance(page.get("data"), list):
                raise ValueError("Intercom returned an invalid articles page shape.")
            articles = page["data"]
            pages = page.get("pages")
            if not isinstance(pages, dict):
                raise ValueError("Intercom returned invalid article pagination metadata.")
            total_count = page.get("total_count")
            if (type(total_count) is not int or not 0 <= total_count <= _MAX_LISTED_ARTICLES or
                    type(pages.get("per_page")) is not int or pages["per_page"] != _PAGE_SIZE or
                    type(pages.get("page")) is not int or pages["page"] != page_number
                    or type(pages.get("total_pages")) is not int or pages["total_pages"] < page_number
                    or pages["total_pages"] > _MAX_PAGES):
                raise ValueError("Intercom article listing exceeds its page limit or has invalid pagination metadata.")
            if reported_total_count is None:
                reported_total_count = total_count
                reported_total_pages = pages["total_pages"]
            elif total_count != reported_total_count or pages["total_pages"] != reported_total_pages:
                raise ValueError("Intercom article pagination metadata changed during listing.")
            if len(articles) > _PAGE_SIZE:
                raise ValueError("Intercom returned more articles than the requested page size.")
            listed += len(articles)
            if listed > _MAX_LISTED_ARTICLES:
                raise ValueError("Intercom exceeds the 2,000-listed-article import limit.")

            for article in articles:
                if not isinstance(article, dict):
                    raise ValueError("Intercom returned an invalid article record.")
                state = article.get("state")
                if not isinstance(state, str) or state not in {"published", "draft"}:
                    raise ValueError("Intercom returned an article with an invalid publication state.")
                if state == "draft":
                    continue
                article_id = article.get("id")
                title, body, updated_at = article.get("title"), article.get("body"), article.get("updated_at")
                if (not isinstance(article_id, str) or not _ARTICLE_ID.fullmatch(article_id)
                        or not isinstance(title, str) or not title.strip()
                        or not isinstance(body, str) or not body.strip()
                        or type(updated_at) is not int or not 0 <= updated_at <= _MAX_UNIX_TIMESTAMP):
                    raise ValueError("Intercom published article is missing a valid ID, title, body, or update timestamp.")
                parent_ids = article.get("parent_ids", [])
                if (not isinstance(parent_ids, list) or
                        any(type(parent_id) is not int or parent_id <= 0 for parent_id in parent_ids)):
                    raise ValueError("Intercom published article has invalid parent collection or section IDs.")
                name = f"articles/{article_id}.html"
                content = (f"<h1>{escape(title)}</h1>\n{body}").encode("utf-8")
                if len(content) > _MAX_ARTICLE_BYTES:
                    raise ValueError("An Intercom article exceeds the 64 MiB per-article limit.")
                if len(objects) >= _MAX_ARTICLES:
                    raise ValueError("Intercom exceeds the 500-published-article import limit.")
                if total_bytes + len(content) > _MAX_TOTAL_BYTES:
                    raise ValueError("Intercom exceeds the 512 MiB total article limit.")
                target = root / name
                if not target.resolve(strict=False).is_relative_to(root):
                    raise ValueError("Intercom article path resolves outside the staging directory.")
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(content)
                objects.append({
                    "document_id": name,
                    "external_id": article_id,
                    "source_sha256": sha256(content).hexdigest(),
                    "size_bytes": len(content),
                    "updated_at": datetime.fromtimestamp(updated_at, tz=UTC).isoformat().replace("+00:00", "Z"),
                    "parent_ids": parent_ids,
                })
                total_bytes += len(content)

            if page_number == pages["total_pages"]:
                break
        else:
            raise ValueError("Intercom Help Center exceeds the 9-page listing limit.")

    if listed != reported_total_count:
        raise ValueError("Intercom article listing was incomplete; total_count did not match downloaded pages.")
    if not objects:
        raise ValueError("Intercom contains no matching published articles.")
    return {"type": "intercom", "api_version": _API_VERSION, "objects": objects}


def _read_page(client: Any, endpoint: str, headers: dict[str, str], params: dict[str, int]) -> bytes:
    for attempt in range(4):
        try:
            with client.stream("GET", endpoint, headers=headers, params=params) as response:
                status = int(response.status_code)
                if status == 429 or 500 <= status <= 599:
                    if attempt == 3:
                        raise RuntimeError(f"Intercom articles request failed with HTTP {status} after retries.")
                    delay = _retry_delay(response.headers.get("Retry-After"), attempt)
                elif status != 200:
                    raise RuntimeError(f"Intercom articles request failed with HTTP {status}.")
                else:
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_PAGE_BYTES:
                            raise ValueError("Intercom articles page exceeds the 16 MiB response limit.")
                        chunks.append(chunk)
                    return b"".join(chunks)
        except (ValueError, RuntimeError):
            raise
        except Exception as error:
            if attempt == 3:
                raise RuntimeError("Intercom articles request failed after retries.") from error
            delay = float(2 ** attempt)
        time.sleep(delay)
    raise RuntimeError("Intercom articles request failed after retries.")


def _retry_delay(value: str | None, attempt: int) -> float:
    if value is not None:
        try:
            return min(max(float(value), 0.0), 30.0)
        except ValueError:
            pass
    return float(2 ** attempt)
