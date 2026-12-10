"""SQLite FTS5 implementation for the local CPU developer retrieval path."""

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout


SQLITE_INDEX_VERSION = sqlite3.sqlite_version
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def build_sqlite_index(clauses: list[dict[str, Any]], directory: Path) -> dict[str, Any]:
    """Create an immutable-by-convention SQLite FTS5 index in a new directory."""
    directory.mkdir()
    path = directory / "index.sqlite3"
    try:
        with sqlite3.connect(path) as connection:
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute(
                "CREATE VIRTUAL TABLE clauses USING fts5("
                "clause_id UNINDEXED, document_id UNINDEXED, chars UNINDEXED, text, "
                "tokenize='unicode61 remove_diacritics 0')"
            )
            connection.executemany(
                "INSERT INTO clauses(clause_id, document_id, chars, text) VALUES (?, ?, ?, ?)",
                [(item["clause_id"], item["document_id"], json.dumps(item["chars"], separators=(",", ":")),
                  item["text"]) for item in clauses],
            )
            connection.commit()
    except sqlite3.OperationalError as error:
        if "fts5" in str(error).lower() or "no such module" in str(error).lower():
            raise RuntimeError("This Python SQLite build does not include FTS5.") from error
        raise RuntimeError("Unable to create the SQLite FTS5 index.") from error
    except sqlite3.Error as error:
        raise RuntimeError("Unable to populate the SQLite FTS5 index.") from error
    return {"engine_version": SQLITE_INDEX_VERSION,
            "index_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _match_query(query: str) -> str:
    """Turn arbitrary user text into a safe FTS5 OR query of quoted tokens."""
    tokens = _WORD.findall(query)
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def search_sqlite_index(
    directory: Path, clauses: list[dict[str, Any]], query: str, limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """Validate indexed rows against the draft and return stable BM25 candidates."""
    path = directory / "index.sqlite3"
    try:
        with FileLock(str(directory / ".grounded-search.lock"), timeout=30):
            try:
                connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
            except sqlite3.Error as error:
                raise RuntimeError("Unable to open the SQLite FTS5 index.") from error
            try:
                try:
                    connection.execute("PRAGMA query_only=ON")
                    rows = connection.execute(
                        "SELECT clause_id, document_id, chars, text FROM clauses ORDER BY clause_id"
                    ).fetchall()
                    expected = [(item["clause_id"], item["document_id"],
                                 json.dumps(item["chars"], separators=(",", ":")), item["text"])
                                for item in clauses]
                    if rows != expected:
                        raise ValueError("Index content does not match the snapshot.")
                    match_query = _match_query(query)
                    if not match_query:
                        return [], 0
                    matches = connection.execute(
                        "SELECT clause_id, bm25(clauses) AS score FROM clauses "
                        "WHERE clauses MATCH ? ORDER BY score ASC, clause_id ASC",
                        (match_query,),
                    ).fetchall()
                    by_id = {item["clause_id"]: item for item in clauses}
                    candidates: list[dict[str, Any]] = []
                    for clause_id, score in matches[:limit]:
                        clause = by_id.get(clause_id)
                        if clause is None:
                            raise ValueError("Index search returned an unknown clause.")
                        candidates.append({
                            "clause": clause["clause_id"], "document": clause["document_id"],
                            "chars": clause["chars"], "text": clause["text"],
                            # FTS5 uses lower values for better matches; expose a positive score.
                            "score": round(-float(score), 6),
                        })
                        for optional in ("page", "source_path", "source_regions"):
                            if optional in clause:
                                candidates[-1][optional] = clause[optional]
                    return candidates, len(matches)
                except ValueError:
                    raise
                except sqlite3.Error as error:
                    raise RuntimeError("Unable to query the SQLite FTS5 index.") from error
            finally:
                connection.close()
    except Timeout as error:
        raise RuntimeError("Timed out waiting for the local index lock.") from error
