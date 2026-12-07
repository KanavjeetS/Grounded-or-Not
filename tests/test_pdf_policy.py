import json
from hashlib import sha256

import pytest
from reportlab.pdfgen import canvas
from typer.testing import CliRunner

from grounded.cli import app
from grounded.evidence import close_evidence
from grounded.policy import compile_text_policies, validate_draft_snapshot
from grounded.retrieval import build_index, search_index
from grounded.snapshot_review import review_snapshot


def make_pdf(path, pages):
    pdf = canvas.Canvas(str(path), invariant=1)
    for text in pages:
        if text is not None:
            pdf.drawString(72, 700, text)
        pdf.showPage()
    pdf.save()


def test_pdf_compiles_with_page_mapped_evidence_and_stable_identity(tmp_path):
    source = tmp_path / "policy.pdf"
    make_pdf(source, ["Refunds within 14 days.", "Clearance is final sale."])
    (tmp_path / "other.txt").write_text("Contact support.", encoding="utf-8")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    assert snapshot == compile_text_policies(tmp_path, include_pdf=True)
    assert validate_draft_snapshot(snapshot) == snapshot
    document = next(d for d in snapshot["documents"] if d["document_id"] == "policy.pdf")
    assert document["source_sha256"] == sha256(source.read_bytes()).hexdigest()
    clauses = [c for c in snapshot["clauses"] if c["document_id"] == "policy.pdf"]
    assert [c["page"] for c in clauses] == [1, 2]
    assert all(document["text"][slice(*c["chars"])] == c["text"] for c in clauses)
    empty_rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    result = close_evidence(snapshot, empty_rules, [clauses[1]["clause_id"]])
    assert result["evidence"][0]["page"] == 2
    reviewed = review_snapshot(snapshot, empty_rules, "I want a refund.")
    assert [item["page"] for item in reviewed["claims"][0]["evidence"] if item["document"] == "policy.pdf"] == [1, 2]


def test_pdf_page_number_survives_index_search(tmp_path):
    directory = tmp_path / "policies"
    directory.mkdir()
    make_pdf(directory / "policy.pdf", ["Refunds within 14 days.", "Clearance is final sale."])
    snapshot = compile_text_policies(directory, include_pdf=True)
    index = tmp_path / "index"
    build_index(snapshot, index)
    results = search_index(snapshot, index, "clearance")
    assert results["candidates"][0]["page"] == 2


def test_pdf_empty_page_is_rejected_instead_of_silently_omitted(tmp_path):
    make_pdf(tmp_path / "scan.pdf", ["Visible text", None])
    with pytest.raises(ValueError, match="OCR or page review"):
        compile_text_policies(tmp_path, include_pdf=True)


def test_pdf_cli_and_page_mapping_integrity(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    make_pdf(policies / "policy.pdf", ["Policy text."])
    output = tmp_path / "snapshot.json"
    result = CliRunner().invoke(app, ["compile", str(policies), "--no-rules", "--out", str(output)])
    assert result.exit_code == 0, result.output
    snapshot = json.loads(output.read_text(encoding="utf-8"))
    snapshot["clauses"][0]["page"] = 2
    content = {key: value for key, value in snapshot.items() if key != "snapshot_id"}
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    snapshot["snapshot_id"] = "sha256:" + sha256(encoded).hexdigest()
    with pytest.raises(ValueError, match="Clause page"):
        validate_draft_snapshot(snapshot)
