"""Bounded, read-only ingestion for Freshdesk solution articles."""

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
_MAX_API_KEY_LENGTH = 512
_MAX_ARTICLES = 500
_MAX_LISTED_RECORDS = 2_000
_MAX_ARTICLE_BYTES = 67_108_864
_MAX_TOTAL_BYTES = 536_870_912
_MAX_PAGE_BYTES = 16_777_216
_PAGE_SIZE = 100
_MAX_PAGES = 11  # The final empty page distinguishes a complete 1,000-record listing.
_MAX_FOLDER_DEPTH = 32


def download_freshdesk_articles(
    subdomain: str, api_key: str, destination: Path,
) -> dict[str, Any]:
    """Download published solution articles and record source-level provenance."""
    if not isinstance(subdomain, str) or not _SUBDOMAIN.fullmatch(subdomain):
        raise ValueError("Freshdesk subdomain must be a lowercase hostname label.")
    if (not isinstance(api_key, str) or not api_key.strip() or len(api_key) > _MAX_API_KEY_LENGTH
            or any(char.isspace() for char in api_key)):
        raise ValueError("A Freshdesk API key is required.")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Freshdesk staging directory must be empty.")
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve(strict=True)

    try:
        httpx = cast(Any, import_module("httpx"))
    except ImportError as error:
        raise RuntimeError(
            "Freshdesk ingestion requires the optional 'connectors' dependency. "
            "Install grounded-or-not[connectors].",
        ) from error

    base_url = f"https://{subdomain}.freshdesk.com/api/v2"
    objects: list[dict[str, Any]] = []
    seen_categories: set[int] = set()
    seen_folders: set[int] = set()
    seen_articles: set[int] = set()
    listed = [0]
    total_bytes = [0]

    with httpx.Client(
        timeout=20.0, follow_redirects=False, auth=(api_key, "X"),
        headers={"Accept": "application/json"},
    ) as client:
        categories = _list_collection(client, f"{base_url}/solutions/categories", listed)
        for category in categories:
            category_id = _identifier(category, "category")
            if category_id in seen_categories:
                raise ValueError("Freshdesk returned a duplicate solution category.")
            seen_categories.add(category_id)
            roots = _list_collection(
                client, f"{base_url}/solutions/categories/{category_id}/folders", listed,
            )
            for folder in roots:
                visit_folder(
                    client, base_url, folder, category_id, 1, seen_folders, seen_articles,
                    listed, objects, total_bytes, root,
                )

    if not objects:
        raise ValueError("Freshdesk contains no matching published solution articles.")
    return {"type": "freshdesk", "subdomain": subdomain, "objects": objects}


def visit_folder(
    client: Any,
    base_url: str,
    folder: dict[str, Any],
    category_id: int,
    depth: int,
    seen_folders: set[int],
    seen_articles: set[int],
    listed: list[int],
    objects: list[dict[str, Any]],
    total_bytes: list[int],
    root: Path,
) -> None:
    if depth > _MAX_FOLDER_DEPTH:
        raise ValueError("Freshdesk solution folder nesting exceeds the 32-level limit.")
    folder_id = _identifier(folder, "folder")
    if folder_id in seen_folders:
        raise ValueError("Freshdesk returned a duplicate or cyclic solution folder.")
    seen_folders.add(folder_id)

    articles = _list_collection(
        client, f"{base_url}/solutions/folders/{folder_id}/articles", listed,
    )
    for article in articles:
        if not isinstance(article.get("status"), int) or isinstance(article.get("status"), bool):
            raise ValueError("Freshdesk returned a solution article with an invalid status.")
        if article["status"] != 2:  # Freshdesk defines status 2 as published.
            continue
        article_id = _identifier(article, "article")
        if article_id in seen_articles:
            raise ValueError("Freshdesk returned a duplicate published solution article.")
        seen_articles.add(article_id)
        title, body, updated_at = article.get("title"), article.get("description"), article.get("updated_at")
        if (not isinstance(title, str) or not title.strip() or not isinstance(body, str) or not body.strip()
                or not isinstance(updated_at, str) or not updated_at.strip()):
            raise ValueError("Freshdesk article is missing a valid title, description, or update timestamp.")
        name = f"articles/{article_id}.html"
        content = (f"<h1>{escape(title)}</h1>\n{body}").encode("utf-8")
        if len(content) > _MAX_ARTICLE_BYTES:
            raise ValueError("A Freshdesk article exceeds the 64 MiB per-article limit.")
        if len(objects) >= _MAX_ARTICLES:
            raise ValueError("Freshdesk exceeds the 500-published-article import limit.")
        if total_bytes[0] + len(content) > _MAX_TOTAL_BYTES:
            raise ValueError("Freshdesk exceeds the 512 MiB total article limit.")
        target = root / name
        if not target.resolve(strict=False).is_relative_to(root):
            raise ValueError("Freshdesk article path resolves outside the staging directory.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            output.write(content)
        objects.append({
            "document_id": name,
            "external_id": str(article_id),
            "source_sha256": sha256(content).hexdigest(),
            "size_bytes": len(content),
            "updated_at": updated_at,
            "category_id": category_id,
            "folder_id": folder_id,
        })
        total_bytes[0] += len(content)

    subfolders = _list_collection(
        client, f"{base_url}/solutions/folders/{folder_id}/subfolders", listed,
    )
    for subfolder in subfolders:
        visit_folder(
            client, base_url, subfolder, category_id, depth + 1, seen_folders, seen_articles,
            listed, objects, total_bytes, root,
        )


def _identifier(record: dict[str, Any], name: str) -> int:
    value = record.get("id")
    if type(value) is not int or value <= 0:
        raise ValueError(f"Freshdesk returned a solution {name} with an invalid ID.")
    return value


def _list_collection(client: Any, endpoint: str, listed: list[int]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for page_number in range(1, _MAX_PAGES + 1):
        params = {"page": page_number, "per_page": _PAGE_SIZE}
        payload = _read_page(client, endpoint, params)
        try:
            page = json.loads(payload)
        except (UnicodeError, json.JSONDecodeError) as error:
            raise ValueError("Freshdesk returned an invalid solution listing page.") from error
        if not isinstance(page, list) or len(page) > _PAGE_SIZE:
            raise ValueError("Freshdesk returned an invalid solution listing page shape.")
        if any(not isinstance(item, dict) for item in page):
            raise ValueError("Freshdesk returned an invalid solution listing record.")
        listed[0] += len(page)
        if listed[0] > _MAX_LISTED_RECORDS:
            raise ValueError("Freshdesk exceeds the 2,000-listed-record import limit.")
        records.extend(page)
        if page_number == _MAX_PAGES:
            if page:
                raise ValueError("Freshdesk listing exceeds the 1,000-record per-collection limit.")
            return records
        if len(page) < _PAGE_SIZE:
            return records
    raise ValueError("Freshdesk listing exceeded its page limit.")


def _read_page(client: Any, endpoint: str, params: dict[str, int]) -> bytes:
    for attempt in range(4):
        try:
            with client.stream("GET", endpoint, params=params) as response:
                status = int(response.status_code)
                if status == 429 or 500 <= status <= 599:
                    if attempt == 3:
                        raise RuntimeError(f"Freshdesk solution request failed with HTTP {status} after retries.")
                    delay = _retry_delay(response.headers.get("Retry-After"), attempt)
                elif status != 200:
                    raise RuntimeError(f"Freshdesk solution request failed with HTTP {status}.")
                else:
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_PAGE_BYTES:
                            raise ValueError("Freshdesk solution page exceeds the 16 MiB response limit.")
                        chunks.append(chunk)
                    return b"".join(chunks)
        except (ValueError, RuntimeError):
            raise
        except Exception as error:
            if attempt == 3:
                raise RuntimeError("Freshdesk solution request failed after retries.") from error
            delay = float(2 ** attempt)
        time.sleep(delay)
    raise RuntimeError("Freshdesk solution request failed after retries.")


def _retry_delay(value: str | None, attempt: int) -> float:
    if value is not None:
        try:
            return min(max(float(value), 0.0), 30.0)
        except ValueError:
            pass
    return float(2 ** attempt)
