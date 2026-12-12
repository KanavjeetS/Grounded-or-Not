"""Bounded, read-only ingestion for Zendesk Help Center articles."""

from __future__ import annotations

from hashlib import sha256
from html import escape
from importlib import import_module
import json
from pathlib import Path
import re
import time
from typing import Any, cast


_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BEARER_TOKEN = re.compile(r"^[A-Za-z0-9\-._~+/]+=*$")
_MAX_ARTICLES = 500
_MAX_LISTED_ARTICLES = 1_000
_MAX_ARTICLE_BYTES = 67_108_864
_MAX_TOTAL_BYTES = 536_870_912
_MAX_PAGE_BYTES = 16_777_216
_MAX_PAGES = 100


def download_zendesk_articles(
    subdomain: str, access_token: str, destination: Path, *, locale: str | None = None,
) -> dict[str, Any]:
    """Download published Help Center articles with an OAuth bearer token."""
    if not isinstance(subdomain, str) or not _SUBDOMAIN.fullmatch(subdomain):
        raise ValueError("Zendesk subdomain must be a lowercase hostname label.")
    if not isinstance(access_token, str) or not _BEARER_TOKEN.fullmatch(access_token):
        raise ValueError("A Zendesk OAuth access token is required.")
    if locale is not None and (not isinstance(locale, str) or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", locale)):
        raise ValueError("Zendesk locale must be a language tag such as en-us.")
    if locale is not None:
        locale = locale.lower()
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Zendesk staging directory must be empty.")
    destination.mkdir(parents=True, exist_ok=True)

    try:
        httpx = cast(Any, import_module("httpx"))
    except ImportError as error:
        raise RuntimeError("Zendesk ingestion requires the optional 'connectors' dependency. Install grounded-or-not[connectors].") from error

    endpoint = f"https://{subdomain}.zendesk.com/api/v2/help_center/articles.json"
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    objects: list[dict[str, Any]] = []
    listed = 0
    total_bytes = 0
    cursor: str | None = None
    seen_cursors: set[str] = set()

    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        for page_number in range(_MAX_PAGES):
            params: dict[str, Any] = {"page[size]": 10}
            if cursor is not None:
                params["page[after]"] = cursor
            payload = _read_page(client, endpoint, headers, params)
            try:
                page = json.loads(payload)
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValueError("Zendesk returned an invalid Help Center page.") from error
            if not isinstance(page, dict) or not isinstance(page.get("articles"), list) or not isinstance(page.get("meta"), dict):
                raise ValueError("Zendesk returned an invalid Help Center page shape.")
            articles = page["articles"]
            if len(articles) > 10:
                raise ValueError("Zendesk returned more articles than the requested page size.")
            listed += len(articles)
            if listed > _MAX_LISTED_ARTICLES:
                raise ValueError("Zendesk Help Center exceeds the 1000-listed-article limit.")

            for article in articles:
                if not isinstance(article, dict):
                    raise ValueError("Zendesk returned an invalid article record.")
                if locale is not None and str(article.get("locale", "")).lower() != locale:
                    continue
                if article.get("draft") is True:
                    continue
                article_id, title, body = article.get("id"), article.get("title"), article.get("body")
                updated_at = article.get("updated_at")
                if (type(article_id) is not int or article_id <= 0 or not isinstance(title, str) or not title.strip()
                        or not isinstance(body, str) or not body.strip() or not isinstance(updated_at, str)):
                    raise ValueError("Zendesk article is missing a valid ID, title, body, or update timestamp.")
                name = f"articles/{article_id}.html"
                content = (f"<h1>{escape(title)}</h1>\n{body}").encode("utf-8")
                if not content or len(content) > _MAX_ARTICLE_BYTES:
                    raise ValueError("A Zendesk article is empty or exceeds the 64 MiB per-article limit.")
                if len(objects) >= _MAX_ARTICLES:
                    raise ValueError("Zendesk Help Center exceeds the 500-article limit.")
                if total_bytes + len(content) > _MAX_TOTAL_BYTES:
                    raise ValueError("Zendesk Help Center exceeds the 512 MiB total download limit.")
                content_hash = sha256(content).hexdigest()
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as output:
                    output.write(content)
                objects.append({
                    "document_id": name,
                    "external_id": str(article_id),
                    "source_sha256": content_hash,
                    "size_bytes": len(content),
                    "updated_at": updated_at,
                })
                total_bytes += len(content)

            meta = page["meta"]
            if meta.get("has_more") is not True:
                break
            next_cursor = meta.get("after_cursor")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise ValueError("Zendesk returned an invalid or repeated cursor.")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            raise ValueError("Zendesk Help Center exceeds the 100-page limit.")

    if not objects:
        raise ValueError("Zendesk Help Center contains no matching published articles.")
    return {
        "type": "zendesk",
        "subdomain": subdomain,
        "locale": locale,
        "objects": objects,
    }


def _read_page(client: Any, endpoint: str, headers: dict[str, str], params: dict[str, Any]) -> bytes:
    for attempt in range(4):
        try:
            with client.stream("GET", endpoint, headers=headers, params=params) as response:
                status = int(response.status_code)
                if status == 429 or 500 <= status <= 599:
                    if attempt == 3:
                        raise RuntimeError(f"Zendesk Help Center request failed with HTTP {status} after retries.")
                    delay = _retry_delay(response.headers.get("Retry-After"), attempt)
                elif status != 200:
                    raise RuntimeError(f"Zendesk Help Center request failed with HTTP {status}.")
                else:
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_PAGE_BYTES:
                            raise ValueError("Zendesk Help Center page exceeds the 16 MiB response limit.")
                        chunks.append(chunk)
                    return b"".join(chunks)
        except (ValueError, RuntimeError):
            raise
        except Exception as error:
            if attempt == 3:
                raise RuntimeError("Zendesk Help Center request failed after retries.") from error
            delay = float(2 ** attempt)
        time.sleep(delay)
    raise RuntimeError("Zendesk Help Center request failed after retries.")


def _retry_delay(value: str | None, attempt: int) -> float:
    if value is not None:
        try:
            return min(max(float(value), 0.0), 30.0)
        except ValueError:
            pass
    return float(2 ** attempt)
