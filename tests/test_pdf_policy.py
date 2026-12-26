import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from typer.testing import CliRunner

from grounded.cli import app
from grounded.action_reasoning import analyze_action
from grounded.evidence import close_evidence
from grounded.policy import adjust_draft_clause_span, compile_text_policies, validate_draft_snapshot
from grounded.docling_ingest import _new_converter
from grounded.policy_diff import compare_snapshots
from grounded.retrieval import build_index, search_index
from grounded.snapshot_review import review_snapshot


def make_pdf(path, pages, title=None):
    # Build the native text-only PDF fixture with our existing production parser's
    # writer; no image codecs or additional test-only PDF dependency are required.
    writer = PdfWriter()
    if title is not None:
        writer.add_metadata({"/Title": title})
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        if text is None:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })}),
        })
        operations = ["BT /F1 12 Tf 20 TL 72 700 Td"]
        for index, line in enumerate(text.splitlines()):
            if index:
                operations.append("T*")
            escaped = line.replace(chr(92), chr(92) * 2).replace("(", chr(92) + "(").replace(")", chr(92) + ")")
            operations.append(f"({escaped}) Tj")
        operations.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(operations).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)
    writer.close()


def test_docling_converter_pins_layout_revision():
    options = SimpleNamespace(
        layout_options=SimpleNamespace(model_spec=SimpleNamespace(
            repo_id="docling-project/docling-layout-heron", revision="main",
        )),
    )

    class PipelineOptions:
        @staticmethod
        def PdfPipelineOptions():
            return options

        @staticmethod
        def RapidOcrOptions(**kwargs):
            return SimpleNamespace(**kwargs, model_size="small")

    class Converter:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    converter_module = SimpleNamespace(
        DocumentConverter=Converter,
        PdfFormatOption=lambda **kwargs: kwargs,
    )
    converter = _new_converter(
        SimpleNamespace(PDF="pdf"), converter_module, PipelineOptions,
        artifacts_path=None, granite=False,
    )

    assert options.layout_options.model_spec.revision == "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8"
    assert converter.kwargs["format_options"]["pdf"]["pipeline_options"] is options
    assert options.do_ocr and options.do_table_structure
    assert options.enable_remote_services is False
    assert options.ocr_options.backend == "torch"
    assert options.ocr_options.lang == ["iso:en"]


def test_docling_converter_rejects_unexpected_layout_model():
    options = SimpleNamespace(layout_options=SimpleNamespace(
        model_spec=SimpleNamespace(repo_id="unexpected/model", revision="main"),
    ))

    class PipelineOptions:
        @staticmethod
        def PdfPipelineOptions():
            return options

        @staticmethod
        def RapidOcrOptions(**kwargs):
            return SimpleNamespace(**kwargs, model_size="small")

    with pytest.raises(RuntimeError, match="unexpected model"):
        _new_converter(
            SimpleNamespace(PDF="pdf"), SimpleNamespace(), PipelineOptions,
            artifacts_path=None, granite=False,
        )


def test_docling_ocr_provenance_hashes_resolved_model_files(tmp_path, monkeypatch):
    import grounded.docling_ingest as docling_ingest

    model_file = tmp_path / "english-recognition.pth"
    model_file.write_bytes(b"synthetic OCR weights")
    options = SimpleNamespace(backend="torch", lang=["iso:en-Latn"], model_size="small")
    reader = SimpleNamespace(cfg=SimpleNamespace(Global=SimpleNamespace(model_root_dir=str(tmp_path))))

    class RapidOcrModel:
        def __init__(self):
            self.options = options
            self.reader = reader

        @staticmethod
        def resolve_ocr_languages():
            return ["en"]

    ocr_model = RapidOcrModel()
    converter = SimpleNamespace(initialized_pipelines={"pdf": SimpleNamespace(ocr_model=ocr_model)})
    model_version = SimpleNamespace(value="PP-OCRv6")
    rapidocr_module = SimpleNamespace(
        _backend_to_engine_type=lambda backend: backend,
        _ppocr_version_for_code=lambda language, backend: model_version,
        _rapidocr_artifacts=lambda *args, **kwargs: {
            "rec": SimpleNamespace(files={model_file: "https://example.invalid/weights"}),
        },
    )
    monkeypatch.setattr(docling_ingest, "import_module", lambda name: rapidocr_module)
    monkeypatch.setattr(docling_ingest, "version", lambda package: "3.10.1")

    result = docling_ingest._ocr_provenance(converter, None)

    assert result["engine"] == "rapidocr"
    assert result["backend"] == "torch"
    assert result["language_code"] == "en"
    assert result["artifact_status"] == "complete"
    assert result["expected_model_artifact_count"] == 1
    assert result["model_artifacts"] == [{
        "filename": model_file.name,
        "sha256": sha256(b"synthetic OCR weights").hexdigest(),
        "size_bytes": len(b"synthetic OCR weights"),
    }]


def test_docling_snapshot_records_and_validates_model_pins(tmp_path, monkeypatch):
    import grounded.docling_ingest as docling_ingest

    source = tmp_path / "policy.pdf"
    make_pdf(source, ["Refunds within 14 days."])
    ocr_provenance = {
        "engine": "rapidocr", "backend": "torch", "language": "iso:en-Latn",
        "language_code": "en", "package_version": "3.10.1", "ppocr_version": "PP-OCRv6",
        "model_size": "small", "artifact_status": "not_loaded",
        "expected_model_artifact_count": 3, "model_artifacts": [],
    }
    monkeypatch.setattr(docling_ingest, "extract_pdf_pages", lambda *args, **kwargs: (["Refunds within 14 days."], [], False, ocr_provenance))
    monkeypatch.setattr(docling_ingest, "docling_version", lambda: "2.157.0")

    snapshot = compile_text_policies(tmp_path, include_pdf=True, pdf_parser="docling", pdf_ocr_language="iso:en")
    config = snapshot["pdf_parser"]
    assert snapshot["compiler"] == "docling-pdf-clauses-0.4"
    assert config["layout_model_revision"] == "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8"
    assert config["table_model_revision"] == "v2.3.0"
    assert config["ocr_engine"] == "rapidocr"
    assert config["ocr_backend"] == "torch"
    assert config["ocr_language"] == "iso:en-Latn"
    assert config["ocr_artifact_status"] == "not_loaded"
    assert validate_draft_snapshot(snapshot) == snapshot

    legacy = json.loads(json.dumps(snapshot))
    legacy["compiler"] = "docling-pdf-clauses-0.3"
    for key in ("ocr_engine", "ocr_backend", "ocr_language", "ocr_language_code", "rapidocr_version", "ocr_model_version", "ocr_model_size",
                "ocr_artifact_status", "ocr_expected_model_artifact_count", "ocr_model_artifacts"):
        legacy["pdf_parser"].pop(key)
    legacy["pdf_parser"]["ocr_engine_selector"] = "auto"
    legacy_content = {key: value for key, value in legacy.items() if key != "snapshot_id"}
    import rfc8785
    legacy["snapshot_id"] = "sha256:" + sha256(rfc8785.dumps(legacy_content)).hexdigest()
    assert validate_draft_snapshot(legacy) == legacy

    tampered = json.loads(json.dumps(snapshot))
    tampered["pdf_parser"]["layout_model_revision"] = "main"
    content = {key: value for key, value in tampered.items() if key != "snapshot_id"}
    # Snapshot identity uses RFC 8785; recompute it with the same canonicalizer.
    tampered["snapshot_id"] = "sha256:" + sha256(rfc8785.dumps(content)).hexdigest()
    with pytest.raises(ValueError, match="PDF parser configuration"):
        validate_draft_snapshot(tampered)


def test_compile_cli_accepts_explicit_pdf_ocr_language(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "policy.txt").write_text("Refunds within 14 days.", encoding="utf-8")
    output = tmp_path / "snapshot.json"

    result = CliRunner().invoke(app, [
        "compile", str(policies), "--no-rules", "--pdf-ocr-language", "iso:fr",
        "--out", str(output),
    ])

    assert result.exit_code == 0, result.output
    assert validate_draft_snapshot(json.loads(output.read_text(encoding="utf-8")))


def test_compile_cli_rejects_invalid_pdf_ocr_language(tmp_path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "policy.txt").write_text("Refunds within 14 days.", encoding="utf-8")
    output = tmp_path / "snapshot.json"

    result = CliRunner().invoke(app, [
        "compile", str(policies), "--no-rules", "--pdf-ocr-language", "english",
        "--out", str(output),
    ])

    assert result.exit_code == 2
    assert "BCP-47 tag prefixed with iso:" in result.output
    assert not output.exists()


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


def test_pdf_clause_span_edit_preserves_page_mapping_and_rejects_page_crossing(tmp_path):
    make_pdf(tmp_path / "policy.pdf", ["Refunds within 14 days.", "Clearance is final sale."])
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    first, second = [clause for clause in snapshot["clauses"] if clause["document_id"] == "policy.pdf"]
    start, end = first["chars"]
    edited, _ = adjust_draft_clause_span(snapshot, {"rules": []}, first["clause_id"], start + 1, end)
    revised = next(clause for clause in edited["clauses"] if clause["document_id"] == "policy.pdf")
    assert revised["page"] == 1
    assert edited["documents"][0]["source_sha256"] == snapshot["documents"][0]["source_sha256"]
    assert validate_draft_snapshot(edited) == edited
    with pytest.raises(ValueError, match="within a single source page"):
        adjust_draft_clause_span(snapshot, {"rules": []}, first["clause_id"], start, second["chars"][0])


def test_pdf_page_number_survives_index_search(tmp_path):
    directory = tmp_path / "policies"
    directory.mkdir()
    make_pdf(directory / "policy.pdf", ["Refunds within 14 days.", "Clearance is final sale."])
    snapshot = compile_text_policies(directory, include_pdf=True)
    index = tmp_path / "index"
    build_index(snapshot, index)
    results = search_index(snapshot, index, "clearance")
    assert results["candidates"][0]["page"] == 2


def test_pdf_single_newline_sections_keep_page_and_source_spans(tmp_path):
    source = tmp_path / "policy.pdf"
    make_pdf(source, ["4.2 Refunds are subject to Section 4.3.\n4.3 Clearance is final sale."])
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    assert snapshot["compiler"] == "pdf-clauses-0.2"
    assert len(snapshot["clauses"]) == 2
    assert all(clause["page"] == 1 for clause in snapshot["clauses"])
    doc = snapshot["documents"][0]["text"]
    assert all(doc[slice(*clause["chars"])] == clause["text"] for clause in snapshot["clauses"])
    rules = {"schema_version": "0.1", "ontology": {}, "rules": []}
    result = close_evidence(snapshot, rules, [snapshot["clauses"][0]["clause_id"]])
    assert len(result["evidence"]) == 2 and not result["reference_analysis"]["issues"]


def test_pdf_rule_source_preserves_page_and_exact_source_span(tmp_path):
    make_pdf(tmp_path / "policy.pdf", ["Refunds within 14 days.", "Clearance is final sale."])
    snapshot = compile_text_policies(tmp_path, include_pdf=True)
    clause = snapshot["clauses"][1]
    rule = {"rule_id": "R1", "kind": "PERMISSION", "subject": "customer", "action": "refund",
            "object": "item", "conditions": [], "exceptions": [], "overridden_by": [],
            "materiality": "informational", "source": [{"clause": clause["clause_id"], "chars": clause["chars"]}],
            "review": {"status": "proposed", "by": []}}
    result = analyze_action(snapshot, {"schema_version": "0.1", "ontology": {}, "rules": [rule]}, "customer", "refund", "item")
    assert result["sources"][0]["page"] == 2
    assert result["sources"][0]["text"] == clause["text"]


def test_diff_detects_pdf_binary_changes_with_identical_extracted_text(tmp_path):
    path = tmp_path / "policy.pdf"
    make_pdf(path, ["Same policy text."], title="Version one")
    before = compile_text_policies(tmp_path, include_pdf=True)
    make_pdf(path, ["Same policy text."], title="Version two")
    after = compile_text_policies(tmp_path, include_pdf=True)
    assert before["documents"][0]["sha256"] == after["documents"][0]["sha256"]
    result = compare_snapshots(before, after)
    document = result["documents"][0]
    assert document["status"] == "modified"
    assert document["before_source_sha256"] != document["after_source_sha256"]
    assert result["clauses"]["retained"][0]["before"]["page"] == 1
    assert result["clauses"]["retained"][0]["after"]["page"] == 1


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
