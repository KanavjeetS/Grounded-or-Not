import json
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from lxml import etree
from docx import Document
from docx.oxml import OxmlElement
from typer.testing import CliRunner

from grounded.action_reasoning import analyze_action
from grounded.cli import app
from grounded.evidence import close_evidence
from grounded.policy import adjust_draft_clause_span, compile_text_policies, validate_draft_snapshot
from grounded.policy_diff import compare_snapshots
from grounded.retrieval import build_index, search_index


def _add_footnote(path, footnote_id: int, text: str | list[str]) -> None:
    word_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    content_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    relationship_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"
    with ZipFile(path, "r") as source:
        files = {name: source.read(name) for name in source.namelist()}

    document = etree.fromstring(files["word/document.xml"])
    paragraph = document.xpath(".//w:body/w:p", namespaces={"w": word_ns})[0]
    run = etree.SubElement(paragraph, f"{{{word_ns}}}r")
    reference = etree.SubElement(run, f"{{{word_ns}}}footnoteReference")
    reference.set(f"{{{word_ns}}}id", str(footnote_id))
    files["word/document.xml"] = etree.tostring(document, xml_declaration=True, encoding="UTF-8", standalone=True)

    footnotes = etree.Element(f"{{{word_ns}}}footnotes", nsmap={"w": word_ns})
    for reserved_id, note_type in ((-1, "separator"), (0, "continuationSeparator")):
        note = etree.SubElement(footnotes, f"{{{word_ns}}}footnote")
        note.set(f"{{{word_ns}}}type", note_type)
        note.set(f"{{{word_ns}}}id", str(reserved_id))
        etree.SubElement(etree.SubElement(note, f"{{{word_ns}}}p"), f"{{{word_ns}}}r")
    note = etree.SubElement(footnotes, f"{{{word_ns}}}footnote")
    note.set(f"{{{word_ns}}}id", str(footnote_id))
    for paragraph_text in [text] if isinstance(text, str) else text:
        paragraph = etree.SubElement(note, f"{{{word_ns}}}p")
        run = etree.SubElement(paragraph, f"{{{word_ns}}}r")
        etree.SubElement(run, f"{{{word_ns}}}t").text = paragraph_text
    files["word/footnotes.xml"] = etree.tostring(footnotes, xml_declaration=True, encoding="UTF-8", standalone=True)

    rel_path = "word/_rels/document.xml.rels"
    relationships = etree.fromstring(files[rel_path])
    relation = etree.SubElement(relationships, f"{{{rel_ns}}}Relationship")
    relation.set("Id", "rIdFootnotes")
    relation.set("Type", relationship_type)
    relation.set("Target", "footnotes.xml")
    files[rel_path] = etree.tostring(relationships, xml_declaration=True, encoding="UTF-8", standalone=True)

    content_types = etree.fromstring(files["[Content_Types].xml"])
    override = etree.SubElement(content_types, f"{{{content_ns}}}Override")
    override.set("PartName", "/word/footnotes.xml")
    override.set("ContentType", "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml")
    files["[Content_Types].xml"] = etree.tostring(content_types, xml_declaration=True, encoding="UTF-8", standalone=True)

    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as destination:
        for name, data in files.items():
            destination.writestr(name, data)
    path.write_bytes(buffer.getvalue())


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
    assert snapshot["compiler"] == "docx-clauses-0.3"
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


def test_docx_clause_span_edit_preserves_structural_path_and_rejects_cross_block(tmp_path):
    doc = Document()
    doc.add_paragraph("Refunds are available within 14 days.")
    doc.add_paragraph("Clearance items are final sale.")
    doc.save(tmp_path / "policy.docx")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    first, second = snapshot["clauses"]
    start, end = first["chars"]
    edited, _ = adjust_draft_clause_span(snapshot, {"rules": []}, first["clause_id"], start + 1, end)
    revised = edited["clauses"][0]
    assert revised["source_path"] == first["source_path"]
    assert validate_draft_snapshot(edited) == edited
    with pytest.raises(ValueError, match="within a single structural source block"):
        adjust_draft_clause_span(snapshot, {"rules": []}, first["clause_id"], start, second["chars"][0])


def test_nested_table_paragraphs_preserve_structural_path(tmp_path):
    doc = Document()
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "Outer paragraph"
    inner = cell.add_table(rows=1, cols=1)
    inner.cell(0, 0).text = "Nested paragraph"
    doc.save(tmp_path / "policy.docx")
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    assert [clause["source_path"] for clause in snapshot["clauses"]] == [[0, 0, 0, 0], [0, 0, 0, 1, 0, 0, 0]]


def test_docx_extracts_headers_and_footers_with_stable_source_paths(tmp_path):
    doc = Document()
    doc.add_paragraph("Body policy.")
    doc.sections[0].header.paragraphs[0].text = "Header policy version 2."
    doc.sections[0].footer.paragraphs[0].text = "Footer: contact support."
    policy = tmp_path / "policy.docx"
    doc.save(policy)

    snapshot = compile_text_policies(tmp_path, include_pdf=True)

    assert snapshot["compiler"] == "docx-clauses-0.3"
    document = snapshot["documents"][0]
    assert document["text"] == "Body policy.\n\nHeader policy version 2.\n\nFooter: contact support."
    assert [clause["text"] for clause in snapshot["clauses"]] == [
        "Body policy.", "Header policy version 2.", "Footer: contact support.",
    ]
    assert [clause["source_path"] for clause in snapshot["clauses"]] == [
        [0], [1, 0, 0, 0], [1, 0, 3, 0],
    ]
    assert all(document["text"][slice(*clause["chars"])] == clause["text"] for clause in snapshot["clauses"])
    assert not any("headers, footers" in item for item in snapshot["limitations"])
    assert validate_draft_snapshot(snapshot) == snapshot


def test_docx_extracts_footnotes_with_recoverable_source_paths(tmp_path):
    policy = tmp_path / "policy.docx"
    doc = Document()
    doc.add_paragraph("Refunds follow the main rule.")
    doc.save(policy)
    _add_footnote(policy, 4, ["Clearance items are excluded.", "See the return exceptions."])

    snapshot = compile_text_policies(tmp_path, include_pdf=True)

    assert snapshot["compiler"] == "docx-clauses-0.3"
    assert snapshot["documents"][0]["text"] == "Refunds follow the main rule.\n\nClearance items are excluded.\n\nSee the return exceptions."
    assert [item["source_path"] for item in snapshot["clauses"]] == [[0], [1, 4, 0, 0], [1, 4, 0, 1]]
    assert "footnotes" not in " ".join(snapshot["limitations"])
    assert validate_draft_snapshot(snapshot) == snapshot
    closure = close_evidence(snapshot, {"schema_version": "0.1", "ontology": {}, "rules": []},
                             [snapshot["clauses"][1]["clause_id"]])
    assert closure["evidence"][0]["source_path"] == [1, 4, 0, 0]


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


@pytest.mark.parametrize("revision_tag", ["ins", "del"])
def test_docx_rejects_tracked_revisions_instead_of_emitting_partial_snapshot(tmp_path, revision_tag):
    doc = Document()
    paragraph = doc.add_paragraph("Existing policy wording.")
    revision = OxmlElement(f"w:{revision_tag}")
    revision.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}id", "1")
    revision.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}author", "Policy editor")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "Changed operative policy wording."
    run.append(text)
    revision.append(run)
    paragraph._p.append(revision)
    doc.save(tmp_path / "tracked.docx")

    with pytest.raises(ValueError, match="tracked changes.*manual review"):
        compile_text_policies(tmp_path, include_pdf=True)


def test_docx_rejects_text_boxes_and_drawing_content(tmp_path):
    doc = Document()
    paragraph = doc.add_paragraph("Ordinary policy wording.")
    drawing = OxmlElement("w:drawing")
    text_box = OxmlElement("w:txbxContent")
    text_box_paragraph = OxmlElement("w:p")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "Policy text hidden in a text box."
    run.append(text)
    text_box_paragraph.append(run)
    text_box.append(text_box_paragraph)
    drawing.append(text_box)
    paragraph._p.append(drawing)
    doc.save(tmp_path / "drawing.docx")

    with pytest.raises(ValueError, match="drawings or embedded content.*manual review"):
        compile_text_policies(tmp_path, include_pdf=True)


def test_docx_rejects_comment_parts_instead_of_emitting_partial_snapshot(tmp_path):
    doc = Document()
    doc.add_paragraph("Ordinary policy wording.")
    path = tmp_path / "commented.docx"
    doc.save(path)
    with ZipFile(path, "r") as source:
        package_files = {name: source.read(name) for name in source.namelist()}
    package_files["word/comments.xml"] = b'<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as destination:
        for name, content in package_files.items():
            destination.writestr(name, content)
    path.write_bytes(buffer.getvalue())

    with pytest.raises(ValueError, match="comments requiring manual review"):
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
