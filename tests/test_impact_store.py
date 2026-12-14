import json
import os
import stat
import sqlite3

import pytest

import grounded.impact_store as impact_store
from grounded.impact_store import load_impact_reviews, store_impact_review


def candidate_review(snapshot_id: str = "snapshot-a") -> dict[str, object]:
    return {"snapshot_id": snapshot_id, "dependencies": {
        "method": "candidate_evidence_closure", "coverage_verified": False,
        "claims": [{"claim_id": "claim-1", "clauses": ["policy/refund"], "rules": []}],
    }}


def test_impact_store_appends_deduplicates_and_filters_by_snapshot(tmp_path):
    database = tmp_path / "state" / "impact-reviews.sqlite3"
    review = candidate_review()
    review["answer"] = "Sensitive answer text must not be stored."

    first = store_impact_review(database, review)
    second = store_impact_review(database, review)
    store_impact_review(database, candidate_review("snapshot-b"))

    assert first["inserted"] is True
    assert second == {**first, "inserted": False}
    assert load_impact_reviews(database, "snapshot-a") == [candidate_review()]
    assert load_impact_reviews(database, "snapshot-b") == [candidate_review("snapshot-b")]
    assert load_impact_reviews(database, "snapshot-missing") == []
    if os.name == "posix":
        assert stat.S_IMODE(database.stat().st_mode) & 0o077 == 0


def test_impact_store_rejects_mutation_and_detects_out_of_band_tampering(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    stored = store_impact_review(database, review)

    with sqlite3.connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM impact_reviews WHERE digest = ?", (stored["digest"],))
        connection.execute("DROP TRIGGER impact_reviews_no_update")
        changed = candidate_review()
        changed["dependencies"]["claims"][0]["clauses"] = ["policy/changed"]  # type: ignore[index]
        connection.execute("UPDATE impact_reviews SET payload = ? WHERE digest = ?",
                           (json.dumps(changed, separators=(",", ":")), stored["digest"]))

    with pytest.raises(ValueError, match="integrity check failed"):
        load_impact_reviews(database, review["snapshot_id"])


def test_impact_store_validates_before_writing_and_rejects_invalid_limits(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    review["dependencies"]["coverage_verified"] = True  # type: ignore[index]
    with pytest.raises(ValueError, match="malformed"):
        store_impact_review(database, review)
    assert not database.exists()

    store_impact_review(database, candidate_review())
    with pytest.raises(ValueError, match="limit"):
        load_impact_reviews(database, "snapshot-a", limit=0)

    store_impact_review(database, {
        "snapshot_id": "snapshot-a", "dependencies": {
            "method": "candidate_evidence_closure", "coverage_verified": False,
            "claims": [{"claim_id": "claim-2", "clauses": [], "rules": []}],
        },
    })
    with pytest.raises(ValueError, match="refusing a partial"):
        load_impact_reviews(database, "snapshot-a", limit=1)


def test_impact_store_rejects_duplicate_json_keys_in_tampered_payload(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    review = candidate_review()
    stored = store_impact_review(database, review)
    tampered = json.dumps(review, separators=(",", ":")).replace('"snapshot_id":"snapshot-a"',
                                                                  '"snapshot_id":"snapshot-a","snapshot_id":"snapshot-a"')
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER impact_reviews_no_update")
        connection.execute("UPDATE impact_reviews SET payload = ? WHERE digest = ?", (tampered, stored["digest"]))

    with pytest.raises(ValueError, match="invalid review artifact"):
        load_impact_reviews(database, review["snapshot_id"])


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits are not portable to Windows ACLs.")
def test_impact_store_refuses_group_or_world_readable_files(tmp_path):
    database = tmp_path / "impact-reviews.sqlite3"
    store_impact_review(database, candidate_review())
    database.chmod(0o644)

    with pytest.raises(ValueError, match="group or other users"):
        store_impact_review(database, candidate_review("snapshot-b"))
    with pytest.raises(ValueError, match="group or other users"):
        load_impact_reviews(database, "snapshot-a")


def test_impact_store_rejects_oversized_payload_before_creating_database(tmp_path, monkeypatch):
    database = tmp_path / "impact-reviews.sqlite3"
    monkeypatch.setattr(impact_store, "_MAX_REVIEW_BYTES", 100)

    with pytest.raises(ValueError, match="exceeds 100 bytes"):
        store_impact_review(database, candidate_review())
    assert not database.exists()
