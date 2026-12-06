import json

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from grounded.api import app as api
from grounded.cli import app as cli
from grounded.policy import compile_text_policies
from grounded.policy_diff import compare_snapshots


def snapshots(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    (old / "policy.txt").write_bytes("Intro 🧾.\r\n\r\nSame.\r\n\r\nSame.\r\n\r\nOld rule.".encode("utf-8"))
    (new / "policy.txt").write_bytes("New prefix.\r\n\r\nIntro 🧾.\r\n\r\nSame.\r\n\r\nNew rule.".encode("utf-8"))
    (old / "removed.txt").write_text("Only old.", encoding="utf-8")
    (new / "added.txt").write_text("Only new.", encoding="utf-8")
    return compile_text_policies(old), compile_text_policies(new)


def test_diff_tracks_exact_occurrences_and_source_spans(tmp_path):
    before, after = snapshots(tmp_path)
    result = compare_snapshots(before, after)
    assert result == compare_snapshots(before, after)
    assert {item["document"]: item["status"] for item in result["documents"]} == {
        "added.txt": "added", "policy.txt": "modified", "removed.txt": "removed"}
    assert [item["text"] for item in result["clauses"]["added"]] == ["Only new.", "New prefix.", "New rule."]
    assert sorted(item["text"] for item in result["clauses"]["removed"]) == ["Old rule.", "Only old.", "Same."]
    assert len(result["clauses"]["retained"]) == 2
    assert result["impact_computed"] is False
    for side, snapshot in (("before", before), ("after", after)):
        docs = {document["document_id"]: document["text"] for document in snapshot["documents"]}
        refs = [pair[side] for pair in result["clauses"]["retained"]]
        refs += result["clauses"]["removed" if side == "before" else "added"]
        for ref in refs:
            assert docs[ref["document"]][slice(*ref["chars"])] == ref["text"]


def test_identical_snapshot_has_no_content_changes(tmp_path):
    before, _ = snapshots(tmp_path)
    result = compare_snapshots(before, before)
    assert not result["clauses"]["added"] and not result["clauses"]["removed"]
    assert len(result["clauses"]["retained"]) == len(before["clauses"])
    assert all(item["status"] == "unchanged" for item in result["documents"])


def test_cli_and_api_compare_same_snapshots_and_reject_tampering(tmp_path):
    before, after = snapshots(tmp_path)
    expected = compare_snapshots(before, after)
    response = TestClient(api).post("/v1/snapshot-diff", json={"before": before, "after": after})
    assert response.status_code == 200 and response.json() == expected
    paths = [tmp_path / "before.json", tmp_path / "after.json"]
    for path, value in zip(paths, (before, after)):
        path.write_text(json.dumps(value), encoding="utf-8")
    runner = CliRunner()
    response = runner.invoke(cli, ["diff", *map(str, paths)])
    assert response.exit_code == 0 and json.loads(response.stdout) == expected
    assert "3 added, 3 removed" in runner.invoke(cli, ["diff", *map(str, paths), "--format", "table"]).stdout
    after["documents"][0]["text"] = "tampered"
    assert TestClient(api).post("/v1/snapshot-diff", json={"before": before, "after": after}).status_code == 422
