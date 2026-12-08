import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from grounded.cli import app
from grounded.policy import compile_text_policies, read_draft_snapshot, validate_draft_snapshot
from grounded.policy_diff import compare_snapshots


def manifest(**documents):
    return {"schema_version": "0.1", "documents": documents}


def policy_record(owner="Returns team", start="2026-01-01", end=None, precedence=10):
    return {"owner": owner, "effective": {"from": start, "to": end}, "precedence": precedence}


def test_metadata_manifest_is_complete_and_integrity_checked(tmp_path):
    (tmp_path / "a.txt").write_text("Refunds within 14 days.", encoding="utf-8")
    (tmp_path / "b.txt").write_text("Clearance is final sale.", encoding="utf-8")
    values = manifest(**{"a.txt": policy_record(), "b.txt": policy_record("Sales", precedence=20)})
    snapshot = compile_text_policies(tmp_path, metadata=values)
    assert validate_draft_snapshot(snapshot) == snapshot
    assert [doc["metadata"] for doc in snapshot["documents"]] == [values["documents"]["a.txt"], values["documents"]["b.txt"]]
    assert "Document owner, effective dates and precedence were not supplied" not in snapshot["limitations"]
    assert any("structured draft diagnostics" in item for item in snapshot["limitations"])
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    assert read_draft_snapshot(path) == snapshot


@pytest.mark.parametrize("values, message", [
    (manifest(**{"a.txt": policy_record()}), "metadata missing"),
    (manifest(**{"unknown.txt": policy_record(), "a.txt": policy_record()}), "unknown document paths"),
    (manifest(**{"a.txt": policy_record(start="2026-02-01", end="2026-02-01")}), "later than start"),
    (manifest(**{"a.txt": policy_record(start="not-a-date")}), "Invalid policy metadata"),
    (manifest(**{"a.txt": policy_record(precedence=True)}), "Invalid policy metadata"),
    ({"schema_version": "0.1", "documents": {"a.txt": {"owner": " "}}}, "Invalid policy metadata"),
])
def test_invalid_metadata_manifests_are_rejected(tmp_path, values, message):
    (tmp_path / "a.txt").write_text("Policy text.", encoding="utf-8")
    if message == "metadata missing":
        (tmp_path / "b.txt").write_text("Second policy.", encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        compile_text_policies(tmp_path, metadata=values)


def test_policy_diff_detects_metadata_only_changes(tmp_path):
    (tmp_path / "a.txt").write_text("Same source text.", encoding="utf-8")
    before = compile_text_policies(tmp_path, metadata=manifest(**{"a.txt": policy_record()}))
    after = compile_text_policies(tmp_path, metadata=manifest(**{"a.txt": policy_record("Updated owner", precedence=20)}))
    assert before["documents"][0]["sha256"] == after["documents"][0]["sha256"]
    result = compare_snapshots(before, after)["documents"][0]
    assert result["status"] == "modified"
    assert result["before_metadata"]["owner"] == "Returns team"
    assert result["after_metadata"]["precedence"] == 20


def test_compile_cli_accepts_metadata_manifest_and_rejects_incomplete_manifest(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "a.txt").write_text("Policy text.", encoding="utf-8")
    metadata_path = tmp_path / "metadata.json"
    metadata_path.write_text(json.dumps(manifest(**{"a.txt": policy_record()})), encoding="utf-8")
    output = tmp_path / "snapshot.json"
    args = ["compile", str(policies), "--metadata", str(metadata_path), "--out", str(output), "--no-rules"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(output.read_text(encoding="utf-8"))["documents"][0]["metadata"]["precedence"] == 10

    incomplete_path = tmp_path / "incomplete.json"
    incomplete_path.write_text(json.dumps(manifest(**{"unknown.txt": policy_record()})), encoding="utf-8")
    failed_output = tmp_path / "failed.json"
    result = CliRunner().invoke(app, ["compile", str(policies), "--metadata", str(incomplete_path), "--out", str(failed_output), "--no-rules"])
    assert result.exit_code == 2
    assert not failed_output.exists()


def test_metadata_schema_copies_match():
    root = Path(__file__).resolve().parents[1]
    assert json.loads((root / "schemas/policy-metadata.schema.json").read_text(encoding="utf-8")) == json.loads(
        (root / "packages/core/grounded/policy-metadata.schema.json").read_text(encoding="utf-8")
    )
