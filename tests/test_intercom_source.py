"""Intercom ingestion handles published content and records immutable provenance."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import pytest

from grounded.intercom_source import download_intercom_articles
from grounded.policy import compile_text_policies, validate_draft_snapshot


class _Response:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = json.dumps(payload).encode()

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def iter_bytes(self):
        yield self.payload


class _Client:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = pages
        self.requests: list[tuple[str, dict[str, str], dict[str, int]]] = []

    def __enter__(self) -> _Client:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def stream(self, method: str, endpoint: str, *, headers: dict[str, str], params: dict[str, int]) -> _Response:
        self.requests.append((endpoint, headers, params))
        return _Response(self.pages[params["page"] - 1])


def _article(**overrides: Any) -> dict[str, Any]:
    return {
        "id": "12345",
        "title": "Refund policy",
        "body": "<p>Refunds are available within 14 days.</p>",
        "state": "published",
        "updated_at": 1_767_225_600,
        "parent_ids": [7],
        **overrides,
    }


def _page(
    number: int, total: int, articles: list[dict[str, Any]], *, total_count: int | None = None,
) -> dict[str, Any]:
    return {"type": "list", "pages": {"page": number, "per_page": 250, "total_pages": total},
            "total_count": len(articles) if total_count is None else total_count, "data": articles}


def test_intercom_published_articles_compile_with_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    client = _Client([_page(1, 1, [_article(), _article(id="12346", state="draft")])])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    staging = tmp_path / "staging"
    connector = download_intercom_articles("test_token", staging)

    assert connector["type"] == "intercom"
    assert connector["api_version"] == "2.18"
    assert [item["external_id"] for item in connector["objects"]] == ["12345"]
    assert client.requests[0][0] == "https://api.intercom.io/articles"
    assert client.requests[0][1]["Authorization"] == "Bearer test_token"
    assert client.requests[0][1]["Intercom-Version"] == "2.18"
    assert client.requests[0][2] == {"page": 1, "per_page": 250}

    content = (staging / "articles" / "12345.html").read_bytes()
    assert connector["objects"][0]["source_sha256"] == sha256(content).hexdigest()
    # Compile the provider document to make the source manifest exactly match the snapshot.
    policy_dir = tmp_path / "policy"
    policy_dir.mkdir()
    (policy_dir / "articles").mkdir()
    (policy_dir / "articles" / "12345.html").write_bytes(content)
    snapshot = compile_text_policies(policy_dir, include_pdf=True, source_connector=connector)
    assert validate_draft_snapshot(snapshot) == snapshot


@pytest.mark.parametrize("token", ["", "bad token", "token\r\nX-Injected: yes"])
def test_intercom_rejects_invalid_tokens(tmp_path: Path, token: str) -> None:
    with pytest.raises(ValueError, match="bearer access token"):
        download_intercom_articles(token, tmp_path / "staging")


def test_intercom_rejects_inconsistent_pagination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    client = _Client([_page(2, 2, [])])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    with pytest.raises(ValueError, match="pagination metadata"):
        download_intercom_articles("test_token", tmp_path / "staging")


def test_intercom_rejects_truncated_page_listing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    client = _Client([_page(1, 1, [_article()], total_count=2)])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    with pytest.raises(ValueError, match="listing was incomplete"):
        download_intercom_articles("test_token", tmp_path / "staging")


def test_intercom_rejects_published_article_with_bad_provenance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    client = _Client([_page(1, 1, [_article(parent_ids=[True])])])
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client)
    with pytest.raises(ValueError, match="parent collection or section IDs"):
        download_intercom_articles("test_token", tmp_path / "staging")
