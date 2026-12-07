import json
from hashlib import sha256

import pytest
from docx import Document
from typer.testing import CliRunner

from grounded.action_reasoning import analyze_action
from grounded.cli import app
from grounded.evidence import close_evidence
from grounded.policy import compile_text_policies, validate_draft_snapshot
from grounded.policy_diff import compare_snapshots
from grounded.retrieval import build_index, search_index


def test_docx_preserves_body_order_table_paths_and_evidence(tmp_path):
    policy = tmp_path / "policy.docx"
    doc = Document()
    doc.add_paragraph("4.2 Refunds are subject to Section 4.3.")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "4.3 Clearance is final sale."
    table.cell(0, 1).text = "Keep the receipt."
    doc.add_paragraph("Contact support.")
    doc.save(policy)
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    assert snapshot == compile_text_policies(tmp_path, include_pdf=True)
    assert validate_draft_snapshot(snapshot) == snapshot
    assert snapshot["compiler"] == "docx-clauses-0.1"
    assert snapshot["documents"][0]["source_sha256"] == sha256(policy.read_bytes()).hexdigest()
    clauses = snapshot["clauses"]
    assert [clause["source_path"] for clause in clauses] == [[0], [1, 0, 0, 0], [1, 0, 1, 0], [2]]
    text = snapshot["documents"][0]["text"]
    assert all(text[slice(*clause["chars"])] == clause["text"] for clause in clauses)
    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    closure = close_evidence(snapshot, rules, [clauses[0]["clause_id"]])
    assert len(closure["evidence"]) == 2
    assert closure["evidence"][1]["source_path"] == [1, 0, 0, 0]
    index = tmp_path / "index"
    build_index(snapshot, index)
    assert search_index(snapshot, index, "clearance")["candidates"][0]["source_path"] == [1, 0, 0, 0]
    assert compare_snapshots(snapshot, snapshot)["clauses"]["retained"][1]["after"]["source_path"] == [1, 0, 0, 0]


def test_docx_rule_source_reports_structural_path(tmp_path):
    doc = Document()
    doc.add_paragraph("Refunds are available.")
    doc.save(tmp_path / "policy.docx")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    clause = snapshot["clauses"][0]
    rule = {"rule_id": "R1", "kind": "PERMISSION", "subject": "customer", "action": "refund", "object": "item",
            "conditions": [], "exceptions": [], "overridden_by": [], "materiality": "informational",
            "source": [{"clause": clause["clause_id"], "chars": clause["chars"]}], "review": {"status": "proposed", "by": []}}
    result = analyze_action(snapshot, {"schema_version": "0.1", "ontology": {}, "rules": [rule]}, "customer", "refund", "item")
    assert result["sources"][0]["source_path"] == [0]


def test_nested_table_paragraphs_preserve_structural_path(tmp_path):
    doc = Document()
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "Outer paragraph"
    inner = cell.add_table(rows=1, cols=1)
    inner.cell(0, 0).text = "Nested paragraph"
    doc.save(tmp_path / "policy.docx")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    assert [clause["source_path"] for clause in snapshot["clauses"]] == [[0, 0, 0, 0], [0, 0, 0, 1, 0, 0, 0]]
    assert validate_draft_snapshot(snapshot) == snapshot


def test_docx_rejects_merged_cells_and_invalid_files(tmp_path):
    doc = Document()
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Merged text"
    path = tmp_path / "policy.docx"
    doc.save(path)
    with pytest.raises(ValueError, match="merged or omitted"):
        compile_text_policies(tmp_path, include_pdf=True)
    path.write_bytes(b"not a docx")
    with pytest.raises(ValueError, match="Unable to extract"):
        compile_text_policies(tmp_path, include_pdf=True)


def test_docx_cli_and_integrity_checks(tmp_path):
    directory = tmp_path / "policies"
    directory.mkdir()
    doc = Document()
    doc.add_paragraph("Refund policy.")
    doc.save(directory / "policy.docx")
    output = tmp_path / "draft.json"
    response = CliRunner().invoke(app, ["compile", str(directory), "--out", str(output), "--no-rules"])
    assert response.exit_code == 0, response.output
    data = json.loads(output.read_text(encoding="utf-8"))
    data["clauses"][0]["source_path"] = [1]
    content = {key: value for key, value in data.items() if key != "snapshot_id"}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    data["snapshot_id"] = "sha256:" + sha256(encoded).hexdigest()
    with pytest.raises(ValueError, match="Clause path"):
        validate_draft_snapshot(data)
