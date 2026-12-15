"""Compile and validate local policy snapshots and draft rule sets.

Document boundaries and extracted layout are versioned compiler outputs that
require human review. Approval, signing, and publication are separate workflows.
Offsets are zero-based Unicode code-point offsets in decoded or extracted text.
"""

from hashlib import sha256
from heapq import heapify, heappop, heappush
from importlib.resources import files
from copy import deepcopy
import json
import math
from pathlib import Path
import re
from datetime import date
from io import BytesIO
from typing import Any, cast
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker
import rfc8785

from grounded.claim_binding import validate_claim_binding_references
from grounded.serialization import load_json


def _hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


_NUMBERED_ID_PREFIX = re.compile(
    r"^(?:#{1,6}[ \t]+)?(?:(?:section|clause)[ \t]+|§[ \t]*)?"
    r"\d+(?:\.\d+)+(?:\([A-Za-z0-9]+\))*(?:[.):][ \t]*|[ \t]+)",
    re.IGNORECASE,
)


def _clause_identity_hash(text: str) -> str:
    """Hash clause wording without a leading section number, which may change."""
    match = _NUMBERED_ID_PREFIX.match(text)
    identity_text = text[match.end():].strip() if match is not None else text
    return _hash(identity_text or text)


def _structural_path(document: dict[str, Any], start: int, end: int) -> list[str]:
    """Return a stable source locator for a clause inside a page, block or paragraph."""
    text = document["text"]
    if "pages" in document:
        part = next((item for item in document["pages"]
                     if item["chars"][0] <= start < end <= item["chars"][1]), None)
        if part is None:
            raise ValueError("Clause span is outside its structural PDF page.")
        prefix = ["page", str(part["page"])]
        part_start, part_end = part["chars"]
    elif "blocks" in document:
        part = next((item for item in document["blocks"]
                     if item["chars"][0] <= start < end <= item["chars"][1]), None)
        if part is None:
            raise ValueError("Clause span is outside its structural source block.")
        prefix = ["block", *(str(value) for value in part["path"])]
        part_start, part_end = part["chars"]
    else:
        paragraphs = text_paragraphs(text)
        paragraph_index = next((index for index, item in enumerate(paragraphs, 1)
                                if item["chars"][0] <= start < item["chars"][1]), None)
        if paragraph_index is None:
            raise ValueError("Clause span is outside its structural paragraph.")
        paragraph = paragraphs[paragraph_index - 1]
        prefix = ["paragraph", str(paragraph_index)]
        part_start, part_end = paragraph["chars"]
    part_text = text[part_start:part_end]
    clauses = policy_clauses(part_text)
    relative_start, relative_end = start - part_start, end - part_start
    clause_index = next((index for index, clause in enumerate(clauses, 1)
                         if clause["chars"] == [relative_start, relative_end]), None)
    if clause_index is None:
        clause_index = next((index for index, clause in enumerate(clauses, 1)
                             if clause["chars"][0] <= relative_start < clause["chars"][1]), None)
    if clause_index is None:
        clause_index = 1 + sum(clause["chars"][1] <= relative_start for clause in clauses)
    return [*prefix, "clause", str(clause_index)]


def _structural_clause_id(document_id: str, path: list[str], identity_hash: str) -> str:
    return f"{document_id}/{'/'.join(path)}#{identity_hash}"


def _policy_metadata_schema() -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads(files("grounded").joinpath("policy-metadata.schema.json").read_text(encoding="utf-8")),
    )


def validate_policy_metadata(manifest: dict[str, Any], document_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Validate a complete metadata manifest keyed by source-relative document path."""
    schema = _policy_metadata_schema()
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(manifest))
    if errors:
        raise ValueError("Invalid policy metadata manifest: " + "; ".join(
            f"{'.'.join(map(str, error.absolute_path)) or 'manifest'}: {error.message}"
            for error in sorted(errors, key=lambda item: list(map(str, item.absolute_path)))))
    records = manifest["documents"]
    unknown = sorted(set(records) - set(document_ids))
    missing = sorted(set(document_ids) - set(records))
    if unknown or missing:
        details = []
        if unknown:
            details.append("unknown document paths: " + ", ".join(unknown))
        if missing:
            details.append("metadata missing for: " + ", ".join(missing))
        raise ValueError("Invalid policy metadata manifest; " + "; ".join(details) + ".")
    for document_id, record in records.items():
        if not record["owner"].strip():
            raise ValueError(f"Policy metadata owner is empty for {document_id!r}.")
        start = date.fromisoformat(record["effective"]["from"])
        end = record["effective"]["to"]
        if end is not None and start >= date.fromisoformat(end):
            raise ValueError(f"Policy metadata effective end must be later than start for {document_id!r}.")
    return deepcopy(records)


def _validate_document_metadata(metadata: dict[str, Any]) -> None:
    schema = _policy_metadata_schema()["$defs"]["document"]
    errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(metadata))
    if errors:
        raise ValueError("Invalid policy document metadata.")
    if not metadata["owner"].strip():
        raise ValueError("Policy document metadata owner cannot be empty.")
    start = date.fromisoformat(metadata["effective"]["from"])
    end = metadata["effective"]["to"]
    if end is not None and start >= date.fromisoformat(end):
        raise ValueError("Policy document effective end must be later than start.")


def _value_errors(ontology: dict[str, Any], variable: str, value: object, location: str) -> list[str]:
    definition = ontology.get(variable)
    if definition is None:
        return [f"{location}: unknown ontology variable {variable!r}."]
    kind = definition["type"]
    valid = {
        "integer": lambda: type(value) is int,
        "number": lambda: type(value) is int or (type(value) is float and math.isfinite(value)),
        "boolean": lambda: type(value) is bool,
        "string": lambda: isinstance(value, str),
        "enum": lambda: isinstance(value, str) and value in definition["values"],
    }[kind]()
    return [] if valid else [f"{location}: value {value!r} does not match {variable!r} ({kind})."]


def _condition_errors(conditions: list[dict[str, Any]], ontology: dict[str, Any], location: str) -> list[str]:
    errors: list[str] = []
    for condition in conditions:
        variable, op, value = condition["var"], condition["op"], condition["value"]
        definition = ontology.get(variable)
        if op == "in":
            if not isinstance(value, list) or not value:
                errors.append(f"{location}: 'in' requires a nonempty list.")
                continue
            values = value
        else:
            values = [value]
        for item in values:
            errors.extend(_value_errors(ontology, variable, item, location))
        if definition:
            if op in {"<", "<=", ">", ">="} and definition["type"] not in {"integer", "number"}:
                errors.append(f"{location}: {op} requires a numeric variable.")
            for attribute in ("unit", "anchor"):
                if condition.get(attribute) != definition.get(attribute):
                    errors.append(f"{location}: {attribute} does not match ontology for {variable!r}.")
    return errors


def validate_assumptions(conditions: list[dict[str, Any]], ontology: dict[str, Any]) -> list[str]:
    """Validate diagnostic constraints using the same schema and types as rule conditions."""
    schema = json.loads(files("grounded").joinpath("policy-ir.schema.json").read_text(encoding="utf-8"))
    array_schema = {"$schema": schema["$schema"], "$defs": schema["$defs"],
                    "type": "array", "items": {"$ref": "#/$defs/condition"}}
    errors = list(Draft202012Validator(array_schema).iter_errors(conditions))
    if errors:
        return [f"assumptions {'.'.join(map(str, error.absolute_path))}: {error.message}"
                for error in sorted(errors, key=lambda item: list(map(str, item.absolute_path)))]
    return _condition_errors(conditions, ontology, "assumptions")


def text_paragraphs(text: str) -> list[dict[str, Any]]:
    """Split plain text into exact, half-open Unicode source spans."""
    boundaries = list(re.finditer(r"(?:\r?\n[ \t]*){2,}", text))
    starts = [0] + [match.end() for match in boundaries]
    ends = [match.start() for match in boundaries] + [len(text)]
    paragraphs: list[dict[str, Any]] = []
    for start, end in zip(starts, ends):
        raw = text[start:end]
        left, right = len(raw) - len(raw.lstrip()), len(raw.rstrip())
        if left < right:
            begin, finish = start + left, start + right
            paragraphs.append({"text": text[begin:finish], "chars": [begin, finish]})
    return paragraphs


_NUMBERED_HEADING = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?(?:(?:section|clause)[ \t]+\d+(?:\.\d+)*|§[ \t]*\d+(?:\.\d+)*|\d+\.\d+(?:\.\d+)*)(?=[.): \t]|$)",
    re.IGNORECASE | re.MULTILINE,
)


def policy_clauses(text: str) -> list[dict[str, Any]]:
    """Propose source-spanned clauses at paragraph and numbered-heading boundaries."""
    clauses: list[dict[str, Any]] = []
    for paragraph in text_paragraphs(text):
        raw = paragraph["text"]
        starts = [0] + [match.start() for match in _NUMBERED_HEADING.finditer(raw) if match.start() > 0]
        ends = starts[1:] + [len(raw)]
        for start, end in zip(starts, ends):
            fragment = raw[start:end]
            begin = paragraph["chars"][0] + start + len(fragment) - len(fragment.lstrip())
            finish = paragraph["chars"][0] + start + len(fragment.rstrip())
            if begin < finish:
                clauses.append({"text": text[begin:finish], "chars": [begin, finish]})
    return clauses


def compile_text_policies(
    directory: Path, *, include_pdf: bool = False, metadata: dict[str, Any] | None = None,
    pdf_parser: str = "pypdf", docling_artifacts: Path | None = None,
    pdf_fallback: str = "none", source_connector: dict[str, Any] | None = None,
    pdf_ocr_language: str = "iso:en",
) -> dict[str, Any]:
    """Create a reproducible, unapproved snapshot from supported documents.

    ``pypdf`` retains the original lightweight extraction behavior. ``docling``
    enables local OCR and layout-aware PDF parsing when the optional extra is
    installed.
    """
    if not isinstance(pdf_ocr_language, str) or not re.fullmatch(
        r"iso:[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", pdf_ocr_language
    ):
        raise ValueError("PDF OCR language must be a BCP-47 tag prefixed with iso:, such as iso:en.")
    if pdf_parser not in {"pypdf", "docling"}:
        raise ValueError("PDF parser must be 'pypdf' or 'docling'.")
    if pdf_fallback not in {"none", "granite_docling"}:
        raise ValueError("PDF fallback must be 'none' or 'granite_docling'.")
    if pdf_fallback != "none" and pdf_parser != "docling":
        raise ValueError("Granite-Docling fallback requires --pdf-parser docling.")
    if not directory.is_dir():
        raise ValueError("Policy input must be a directory.")
    entries = sorted(directory.rglob("*"), key=lambda path: path.relative_to(directory).as_posix())
    if any(path.is_symlink() for path in entries):
        raise ValueError("Policy directories must not contain symbolic links.")
    files = [path for path in entries if path.is_file()]
    if not files:
        raise ValueError("The policy directory contains no documents.")
    allowed = {".txt", ".pdf", ".docx", ".html", ".htm"} if include_pdf else {".txt"}
    if any(path.suffix.lower() not in allowed for path in files):
        raise ValueError("Only UTF-8 .txt" + (", .pdf, .docx, .html, and .htm" if include_pdf else "") + " policy documents are supported by this compiler.")
    document_ids = [path.relative_to(directory).as_posix() for path in files]
    metadata_by_document = validate_policy_metadata(metadata, document_ids) if metadata is not None else {}

    documents: list[dict[str, Any]] = []
    clauses: list[dict[str, Any]] = []
    granite_fallback_used = False
    ocr_provenance: dict[str, Any] | None = None
    for path in files:
        name = path.relative_to(directory).as_posix()
        source = path.read_bytes()
        page_ranges: list[dict[str, Any]] | None = None
        block_ranges: list[dict[str, Any]] | None = None
        text: str
        if path.suffix.lower() == ".pdf":
            docling_regions: list[dict[str, Any]] = []
            if pdf_parser == "docling":
                from grounded.docling_ingest import extract_pdf_pages
                try:
                    pages, docling_regions, used_granite, current_ocr_provenance = extract_pdf_pages(
                        path, artifacts_path=docling_artifacts,
                        granite_fallback=pdf_fallback == "granite_docling",
                        ocr_language=pdf_ocr_language,
                    )
                    granite_fallback_used = granite_fallback_used or used_granite
                    if ocr_provenance is None:
                        ocr_provenance = current_ocr_provenance
                    else:
                        for key in ("engine", "backend", "language", "language_code", "package_version",
                                    "ppocr_version", "model_size", "expected_model_artifact_count"):
                            if ocr_provenance.get(key) != current_ocr_provenance.get(key):
                                raise RuntimeError("Docling OCR configuration changed while compiling the source set.")
                        artifacts_by_name = {
                            item["filename"]: item for item in ocr_provenance["model_artifacts"]
                        }
                        for item in current_ocr_provenance["model_artifacts"]:
                            prior = artifacts_by_name.get(item["filename"])
                            if prior is not None and prior != item:
                                raise RuntimeError("Docling OCR model files changed while compiling the source set.")
                            artifacts_by_name[item["filename"]] = item
                        ocr_provenance["model_artifacts"] = [
                            artifacts_by_name[name] for name in sorted(artifacts_by_name)
                        ]
                        expected_count = ocr_provenance["expected_model_artifact_count"]
                        present_count = len(ocr_provenance["model_artifacts"])
                        ocr_provenance["artifact_status"] = (
                            "complete" if present_count == expected_count else
                            "not_loaded" if present_count == 0 else "partial"
                        )
                except RuntimeError:
                    raise
                except Exception as error:
                    raise ValueError(f"Unable to extract PDF with Docling: {name}") from error
                if not isinstance(current_ocr_provenance, dict):
                    raise RuntimeError("Docling returned no OCR execution provenance.")
            else:
                from pypdf import PdfReader
                from pypdf.errors import PdfReadError
                try:
                    reader = PdfReader(BytesIO(source), strict=True)
                    if reader.is_encrypted:
                        raise ValueError(f"Encrypted PDF is not supported: {name}")
                    pages = [page.extract_text() for page in reader.pages]
                except (PdfReadError, OSError, EOFError, KeyError, TypeError, IndexError) as error:
                    raise ValueError(f"Unable to extract PDF text: {name}") from error
            if not pages or any(not page.strip() for page in pages):
                raise ValueError(f"PDF has a page without extractable text after {pdf_parser} parsing; OCR or page review is required: {name}")
            page_ranges, offset = [], 0
            for page_number, page in enumerate(pages, 1):
                page_record: dict[str, Any] = {"page": page_number, "chars": [offset, offset + len(page)]}
                if pdf_parser == "docling":
                    page_regions = [region for region in docling_regions if region["page"] == page_number]
                    page_record["size"] = page_regions[0]["page_size"] if page_regions else None
                    page_record["regions"] = [
                        {**region, "chars": [offset + region["chars"][0], offset + region["chars"][1]]}
                        for region in page_regions
                    ]
                page_ranges.append(page_record)
                offset += len(page) + 2
            text = "\n\n".join(pages)
        elif path.suffix.lower() == ".docx":
            from grounded.docx_ingest import extract_docx
            text, block_ranges = extract_docx(source, name)
        elif path.suffix.lower() in {".html", ".htm"}:
            from grounded.html_ingest import extract_html
            text, block_ranges = extract_html(source, name)
        else:
            # Decode bytes directly to retain CRLF and every source character.
            text = source.decode("utf-8")
        if not text.strip():
            raise ValueError(f"Policy document is empty: {name}")
        document: dict[str, Any] = {"document_id": name, "sha256": _hash(text), "text": text}
        if name in metadata_by_document:
            document["metadata"] = metadata_by_document[name]
        if page_ranges is not None:
            document.update({"source_sha256": sha256(source).hexdigest(), "pages": page_ranges})
        if block_ranges is not None:
            document.update({"source_sha256": sha256(source).hexdigest(), "blocks": block_ranges,
                             "format": "docx" if path.suffix.lower() == ".docx" else "html"})
        documents.append(document)
        if page_ranges is not None:
            parts: list[tuple[int | None, list[int] | None, int, str]] = [
                (page["page"], None, page["chars"][0], text[slice(*page["chars"])])
                for page in page_ranges
            ]
        elif block_ranges is not None:
            parts = [
                (None, block["path"], block["chars"][0], text[slice(*block["chars"])])
                for block in block_ranges
            ]
        else:
            parts = [(None, None, 0, text)]
        clause_page_number: int | None
        clause_source_path: list[int] | None
        part_start: int
        part_text: str
        for clause_page_number, clause_source_path, part_start, part_text in parts:
            for paragraph in policy_clauses(part_text):
                clause_start, clause_end = paragraph["chars"]
                clause_start += part_start
                clause_end += part_start
                clause_text = paragraph["text"]
                content_hash = _hash(clause_text)
                structure = _structural_path(document, clause_start, clause_end)
                identity_hash = _clause_identity_hash(clause_text)
                clause: dict[str, Any] = {
                    "clause_id": _structural_clause_id(name, structure, identity_hash),
                    "document_id": name,
                    "text": clause_text,
                    "chars": [clause_start, clause_end],
                    "content_hash": content_hash,
                    "identity_hash": identity_hash,
                    "structural_path": structure,
                }
                if clause_page_number is not None:
                    if page_ranges is None:
                        raise RuntimeError("PDF clause has no page mapping.")
                    clause["page"] = clause_page_number
                    page_record = next(page for page in page_ranges if page["page"] == clause_page_number)
                    overlapping_regions = [
                        {key: value for key, value in region.items() if key != "page"}
                        for region in page_record.get("regions") or []
                        if region["chars"][0] < clause_end and clause_start < region["chars"][1]
                    ]
                    if overlapping_regions:
                        clause["source_regions"] = overlapping_regions
                if clause_source_path is not None:
                    clause["source_path"] = clause_source_path
                clauses.append(clause)

    limitations = [
        "Paragraph and numbered-heading boundaries are heuristic",
        "Rule extraction and approval are not available",
    ]
    snapshot: dict[str, Any] = {
        "schema_version": "0.1",
        "clause_id_format": "structural-path-v1",
        "compiler": ("html-clauses-0.1" if any(path.suffix.lower() in {".html", ".htm"} for path in files) else
                     "docx-clauses-0.3" if any(path.suffix.lower() == ".docx" for path in files) else
                     "docling-pdf-clauses-0.4" if pdf_parser == "docling" and any(path.suffix.lower() == ".pdf" for path in files) else
                     "pdf-clauses-0.2" if any(path.suffix.lower() == ".pdf" for path in files) else "text-clauses-0.2"),
        "status": "draft",
        "documents": documents,
        "clauses": clauses,
        "rules": [],
        "limitations": limitations,
    }
    if source_connector is not None:
        snapshot["source_connector"] = source_connector
    has_pdf = any(path.suffix.lower() == ".pdf" for path in files)
    if has_pdf:
        if pdf_parser == "docling":
            from grounded.docling_ingest import (
                GRANITE_DOCLING_MODEL,
                GRANITE_DOCLING_REVISION,
                LAYOUT_MODEL,
                LAYOUT_MODEL_REVISION,
                TABLE_MODEL,
                TABLE_MODEL_REVISION,
                OCR_ENGINE,
                OCR_BACKEND,
                docling_version,
            )
            snapshot["limitations"].append("Docling local OCR and layout extraction are enabled; verify source pages and clause boundaries before use")
            snapshot["limitations"].append("Granite-Docling fallback is opt-in and uses textless-source-page and heuristic-complex-table triggers; extraction confidence is not yet calibrated")
            snapshot["limitations"].append("PDF source boxes and dashboard highlights are included only when Docling element text maps exactly to the exported page text; unmatched elements remain page-only")
            snapshot["pdf_parser"] = {
                "name": "docling", "table_structure": True, "ocr": True, "remote_services": False,
                "fallback": pdf_fallback, "fallback_triggered": granite_fallback_used,
                "docling_version": docling_version(),
                "layout_model": LAYOUT_MODEL,
                "layout_model_revision": LAYOUT_MODEL_REVISION,
                "table_model": TABLE_MODEL,
                "table_model_revision": TABLE_MODEL_REVISION,
                "ocr_engine": OCR_ENGINE,
                "ocr_backend": OCR_BACKEND,
                "ocr_language": ocr_provenance["language"] if ocr_provenance is not None else pdf_ocr_language,
                "ocr_language_code": ocr_provenance["language_code"] if ocr_provenance is not None else None,
                "rapidocr_version": ocr_provenance["package_version"] if ocr_provenance is not None else None,
                "ocr_model_version": ocr_provenance["ppocr_version"] if ocr_provenance is not None else None,
                "ocr_model_size": ocr_provenance["model_size"] if ocr_provenance is not None else None,
                "ocr_artifact_status": ocr_provenance["artifact_status"] if ocr_provenance is not None else None,
                "ocr_expected_model_artifact_count": ocr_provenance["expected_model_artifact_count"] if ocr_provenance is not None else None,
                "ocr_model_artifacts": ocr_provenance["model_artifacts"] if ocr_provenance is not None else None,
                "fallback_model": GRANITE_DOCLING_MODEL if pdf_fallback == "granite_docling" else None,
                "fallback_model_revision": GRANITE_DOCLING_REVISION if pdf_fallback == "granite_docling" else None,
            }
            if granite_fallback_used:
                snapshot["limitations"].append("Granite-Docling ran for a PDF with a textless source page or a complex-table heuristic; review the conversion and evidence")
        else:
            snapshot["limitations"].append("PDF text extraction is not layout-aware; OCR and visual verification are not available")
    if any(path.suffix.lower() in {".html", ".htm"} for path in files):
        snapshot["limitations"].append("HTML extraction uses semantic text blocks; CSS layout, external resources, script-generated content and visual rendering are not evaluated")
    if metadata is None:
        snapshot["limitations"].append("Document owner, effective dates and precedence were not supplied")
    snapshot["limitations"].append("Source dates and precedence are used only by structured draft diagnostics; they do not certify, publish, or fully resolve policy rules")
    snapshot["snapshot_hash_format"] = "RFC8785"
    try:
        encoded = rfc8785.dumps(snapshot)
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Snapshot cannot be represented as canonical JSON.") from error
    snapshot["snapshot_id"] = f"sha256:{sha256(encoded).hexdigest()}"
    return snapshot


def source_spans_cover_clause(
    clause: dict[str, Any], rules: list[dict[str, Any]], rule_ids: set[str] | None = None,
) -> bool:
    """Return whether the selected rule citations continuously cover a clause."""
    clause_id = clause["clause_id"]
    start, end = clause["chars"]
    intervals = sorted(
        source["chars"]
        for rule in rules if rule_ids is None or rule["rule_id"] in rule_ids
        for source in rule["source"] if source["clause"] == clause_id
    )
    cursor = start
    for span_start, span_end in intervals:
        if span_start > cursor:
            break
        cursor = max(cursor, span_end)
    return bool(cursor >= end)


def validate_rules(rule_set: dict[str, Any], snapshot: dict[str, Any]) -> list[str]:
    """Return schema and source-integrity errors for a proposed rule set.

    A valid result is still a proposal. This check does not review faithfulness,
    resolve policy conflicts or publish the snapshot.
    """
    schema = json.loads(files("grounded").joinpath("policy-ir.schema.json").read_text(encoding="utf-8"))
    validation_errors = list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(rule_set))
    if validation_errors:
        return [f"{'.'.join(map(str, error.absolute_path)) or 'rule set'}: {error.message}"
                for error in sorted(validation_errors, key=lambda item: list(map(str, item.absolute_path)))]

    errors: list[str] = []
    ontology = rule_set["ontology"]
    for name, definition in ontology.items():
        for bound in ("minimum", "maximum"):
            if bound in definition:
                value = definition[bound]
                numeric = type(value) is int or (type(value) is float and math.isfinite(value))
                if not numeric or (definition["type"] == "integer" and type(value) is not int):
                    errors.append(f"Ontology {name!r}: {bound} has an invalid numeric type.")
        if ("minimum" in definition and "maximum" in definition and
            definition["minimum"] > definition["maximum"]):
            errors.append(f"Ontology {name!r}: minimum exceeds maximum.")
    clauses = {clause["clause_id"]: clause for clause in snapshot["clauses"]}
    documents = {doc["document_id"]: doc for doc in snapshot["documents"]}
    rule_ids = [rule["rule_id"] for rule in rule_set["rules"]]
    if len(rule_ids) != len(set(rule_ids)):
        errors.append("Rule IDs must be unique.")

    for rule in rule_set["rules"]:
        rule_id = rule["rule_id"]
        for relation in ("exceptions", "overridden_by"):
            for target in rule[relation]:
                if target not in rule_ids or target == rule_id:
                    errors.append(f"{rule_id}: invalid {relation} reference {target!r}.")
        for variable, values in rule.get("applies_to", {}).items():
            for value in values:
                errors.extend(_value_errors(ontology, variable, value, f"{rule_id} applies_to"))
        errors.extend(_condition_errors(rule["conditions"], ontology, rule_id))
        for source in rule["source"]:
            clause = clauses.get(source["clause"])
            if clause is None:
                errors.append(f"{rule_id}: unknown source clause {source['clause']!r}.")
                continue
            start, end = source["chars"]
            document = documents[clause["document_id"]]["text"]
            clause_start, clause_end = clause["chars"]
            if not (clause_start <= start < end <= clause_end <= len(document)):
                errors.append(f"{rule_id}: source span lies outside clause {source['clause']!r}.")
        effective = rule.get("effective")
        if effective and effective["to"] is not None and effective["from"] >= effective["to"]:
            errors.append(f"{rule_id}: effective end must be later than start.")
    errors.extend(validate_claim_binding_references(rule_set))
    for binding in rule_set.get("claim_bindings", []):
        errors.extend(_condition_errors(binding["claim"]["conditions"], ontology, binding["binding_id"]))
    coverage_reviews = rule_set.get("source_coverage_reviews", [])
    review_clause_ids = [item["clause_id"] for item in coverage_reviews]
    if len(review_clause_ids) != len(set(review_clause_ids)):
        errors.append("Source coverage reviews must contain at most one record per clause.")
    rule_by_id = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    for item in coverage_reviews:
        clause_id = item["clause_id"]
        if clause_id not in clauses:
            errors.append(f"Source coverage review references unknown clause {clause_id!r}.")
            continue
        disposition = item["disposition"]
        referenced_rules = [rule_by_id[rule_id] for rule_id in item["rule_ids"] if rule_id in rule_by_id]
        if len(referenced_rules) != len(item["rule_ids"]):
            errors.append(f"{clause_id}: source coverage review references an unknown rule.")
        citing_rule_ids = {rule["rule_id"] for rule in referenced_rules
                           if any(source["clause"] == clause_id for source in rule["source"])}
        if disposition == "GOVERNING":
            if not item["rule_ids"] or citing_rule_ids != set(item["rule_ids"]):
                errors.append(f"{clause_id}: a governing source review must list rules that cite this clause.")
        elif disposition == "NON_GOVERNING":
            if item["rule_ids"]:
                errors.append(f"{clause_id}: a non-governing source review cannot list policy rules.")
            if not item["rationale"].strip():
                errors.append(f"{clause_id}: a non-governing source review requires a rationale.")
        elif item["rule_ids"]:
            errors.append(f"{clause_id}: an unresolved source review cannot list policy rules.")
    return errors


def validate_exception_graph(rule_set: dict[str, Any]) -> list[str]:
    """Check exception edge compatibility, acyclicity, and supported depth."""
    rules = {rule["rule_id"]: rule for rule in rule_set["rules"]}
    errors: list[str] = []
    children: dict[str, list[str]] = {identifier: [] for identifier in rules}
    indegree = dict.fromkeys(rules, 0)
    for rule in rule_set["rules"]:
        for target_id in rule["exceptions"]:
            target = rules.get(target_id)
            if target is None:
                continue
            scope = (rule["subject"], rule["action"], rule["object"])
            target_scope = (target["subject"], target["action"], target["object"])
            if scope != target_scope or rule["kind"] == target["kind"]:
                errors.append(
                    f"{rule['rule_id']}: exception {target_id!r} must have opposite kind and the same action scope."
                )
                continue
            children[rule["rule_id"]].append(target_id)
            indegree[target_id] += 1

    pending = [identifier for identifier, count in indegree.items() if count == 0]
    heapify(pending)
    depth = dict.fromkeys(rules, 1)
    visited = 0
    depth_exceeded = False
    while pending:
        identifier = heappop(pending)
        visited += 1
        if depth[identifier] > 32:
            depth_exceeded = True
        for target_id in sorted(children[identifier]):
            depth[target_id] = max(depth[target_id], depth[identifier] + 1)
            indegree[target_id] -= 1
            if indegree[target_id] == 0:
                heappush(pending, target_id)
    if depth_exceeded:
        errors.append("Exception graph exceeds the supported depth limit of 32.")
    if visited != len(rules):
        errors.append("Exception graph contains a cycle.")
    return errors


def _valid_git_source_provenance(connector: dict[str, Any]) -> bool:
    repository = connector.get("repository")
    if not isinstance(repository, str) or len(repository) > 2_048:
        return False
    try:
        parsed_repository = urlsplit(repository)
        repository_valid = (
            bool(parsed_repository.hostname) and
            parsed_repository.username is None and parsed_repository.password is None
            if parsed_repository.scheme == "https" else
            parsed_repository.scheme == "file" and not parsed_repository.netloc and bool(parsed_repository.path)
        )
    except ValueError:
        return False
    ref = connector.get("ref")
    ref_valid = (
        isinstance(ref, str) and len(ref) <= 255 and
        (ref == "HEAD" or (
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", ref) is not None and
            ".." not in ref and "//" not in ref and "@{" not in ref and
            not ref.endswith(("/", ".")) and not ref.startswith("-")
        ))
    )
    commit = connector.get("commit_sha")
    prefix = connector.get("path_prefix")
    prefix_valid = (
        isinstance(prefix, str) and prefix == "." or
        isinstance(prefix, str) and bool(prefix) and not prefix.startswith("/") and
        not prefix.endswith("/") and "\\" not in prefix and "\0" not in prefix and
        ":" not in prefix and all(part not in {"", ".", ".."} for part in prefix.split("/"))
    )
    return (
        repository_valid and not parsed_repository.query and not parsed_repository.fragment and ref_valid and
        isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) is not None and
        prefix_valid
    )


def validate_draft_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Check the content hash and text spans of a supported draft snapshot."""
    if not isinstance(snapshot, dict) or snapshot.get("status") != "draft" or snapshot.get("compiler") not in {"plain-text-0.1", "pdf-text-0.1", "text-clauses-0.2", "pdf-clauses-0.2", "docling-pdf-clauses-0.1", "docling-pdf-clauses-0.2", "docling-pdf-clauses-0.3", "docling-pdf-clauses-0.4", "docx-clauses-0.1", "docx-clauses-0.2", "docx-clauses-0.3", "html-clauses-0.1"}:
        raise ValueError("Expected a draft snapshot from a supported policy compiler.")
    clause_id_format = snapshot.get("clause_id_format")
    if clause_id_format not in {None, "structural-path-v1"}:
        raise ValueError("Unsupported clause ID format.")
    claimed_id = snapshot.get("snapshot_id")
    content = {key: value for key, value in snapshot.items() if key != "snapshot_id"}
    hash_format = snapshot.get("snapshot_hash_format")
    if "snapshot_hash_format" in snapshot and hash_format != "RFC8785":
        raise ValueError("Unsupported snapshot hash format.")
    if "snapshot_hash_format" in snapshot:
        try:
            canonical = rfc8785.dumps(content)
        except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
            raise ValueError("Snapshot cannot be represented as canonical JSON.") from error
    else:
        canonical = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if claimed_id != f"sha256:{sha256(canonical).hexdigest()}":
        raise ValueError("Snapshot integrity check failed.")
    try:
        documents: dict[str, str] = {}
        document_records: dict[str, dict[str, Any]] = {}
        for document in snapshot["documents"]:
            document_id, text = document["document_id"], document["text"]
            if not isinstance(document_id, str) or not isinstance(text, str) or document_id in documents:
                raise ValueError("Invalid or duplicate document ID.")
            if document["sha256"] != _hash(text):
                raise ValueError("Document content hash does not match.")
            if "metadata" in document:
                _validate_document_metadata(document["metadata"])
            if "pages" in document:
                pages = document["pages"]
                if (snapshot["compiler"] not in {"pdf-text-0.1", "pdf-clauses-0.2", "docling-pdf-clauses-0.1", "docling-pdf-clauses-0.2", "docling-pdf-clauses-0.3", "docling-pdf-clauses-0.4", "docx-clauses-0.1", "docx-clauses-0.2", "docx-clauses-0.3", "html-clauses-0.1"} or
                    not isinstance(pages, list) or not pages or
                    not isinstance(document.get("source_sha256"), str) or
                    not re.fullmatch(r"[0-9a-f]{64}", document["source_sha256"])):
                    raise ValueError("Invalid PDF page mapping.")
                parser_config = snapshot.get("pdf_parser")
                legacy_docling_config = {
                    "name": "docling", "table_structure": True, "ocr": True, "remote_services": False,
                }
                if snapshot["compiler"] == "docling-pdf-clauses-0.1":
                    parser_config_invalid = parser_config != legacy_docling_config
                else:
                    parser_config_invalid = (
                        not isinstance(parser_config, dict) or parser_config.get("name") != "docling" or
                        parser_config.get("table_structure") is not True or parser_config.get("ocr") is not True or
                        parser_config.get("remote_services") is not False or
                        parser_config.get("fallback") not in {"none", "granite_docling"} or
                        type(parser_config.get("fallback_triggered")) is not bool or
                        not isinstance(parser_config.get("docling_version"), str) or not parser_config["docling_version"] or
                        (snapshot["compiler"] == "docling-pdf-clauses-0.3" and (
                            parser_config.get("layout_model") != "docling-project/docling-layout-heron" or
                            parser_config.get("layout_model_revision") != "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8" or
                            parser_config.get("table_model") != "docling-project/docling-models" or
                            parser_config.get("table_model_revision") != "v2.3.0" or
                            parser_config.get("ocr_engine_selector") != "auto"
                        )) or
                        (snapshot["compiler"] == "docling-pdf-clauses-0.4" and (
                            parser_config.get("layout_model") != "docling-project/docling-layout-heron" or
                            parser_config.get("layout_model_revision") != "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8" or
                            parser_config.get("table_model") != "docling-project/docling-models" or
                            parser_config.get("table_model_revision") != "v2.3.0" or
                            parser_config.get("ocr_engine") != "rapidocr" or
                            parser_config.get("ocr_backend") != "torch" or
                            not isinstance(parser_config.get("ocr_language"), str) or
                            not re.fullmatch(r"iso:[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", parser_config["ocr_language"]) or
                            not isinstance(parser_config.get("ocr_language_code"), str) or
                            not parser_config["ocr_language_code"] or
                            not isinstance(parser_config.get("rapidocr_version"), str) or
                            not parser_config["rapidocr_version"] or
                            parser_config.get("ocr_model_version") not in {"PP-OCRv4", "PP-OCRv5", "PP-OCRv6"} or
                            parser_config.get("ocr_model_size") not in {"tiny", "small", "medium"} or
                            parser_config.get("ocr_artifact_status") not in {"not_loaded", "partial", "complete"} or
                            type(parser_config.get("ocr_expected_model_artifact_count")) is not int or
                            parser_config["ocr_expected_model_artifact_count"] < 1 or
                            not isinstance(parser_config.get("ocr_model_artifacts"), list) or
                            len(parser_config["ocr_model_artifacts"]) > parser_config["ocr_expected_model_artifact_count"] or
                            any(
                                not isinstance(item, dict) or
                                set(item) != {"filename", "sha256", "size_bytes"} or
                                not isinstance(item.get("filename"), str) or
                                not item["filename"] or "/" in item["filename"] or "\\" in item["filename"] or
                                not isinstance(item.get("sha256"), str) or
                                not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) or
                                type(item.get("size_bytes")) is not int or item["size_bytes"] < 1
                                for item in parser_config["ocr_model_artifacts"]
                            ) or
                            len({item["filename"] for item in parser_config["ocr_model_artifacts"] if isinstance(item, dict) and isinstance(item.get("filename"), str)})
                            != len(parser_config["ocr_model_artifacts"]) or
                            (parser_config["ocr_artifact_status"] == "complete" and
                             len(parser_config["ocr_model_artifacts"]) != parser_config["ocr_expected_model_artifact_count"]) or
                            (parser_config["ocr_artifact_status"] == "not_loaded" and parser_config["ocr_model_artifacts"]) or
                            (parser_config["ocr_artifact_status"] == "partial" and (
                                not parser_config["ocr_model_artifacts"] or
                                len(parser_config["ocr_model_artifacts"]) >= parser_config["ocr_expected_model_artifact_count"]
                            ))
                        )) or
                        (parser_config.get("fallback") == "granite_docling" and (
                            parser_config.get("fallback_model") != "ibm-granite/granite-docling-258M" or
                            parser_config.get("fallback_model_revision") != "cfc93c2fafd4b19bc7ea2f4206d4579d0ab9de6a"
                        )) or
                        (parser_config.get("fallback") == "none" and (
                            parser_config.get("fallback_model") is not None or
                            parser_config.get("fallback_model_revision") is not None or
                            parser_config.get("fallback_triggered") is True
                        ))
                    )
                if "pdf_parser" in snapshot and parser_config_invalid:
                    raise ValueError("Invalid PDF parser configuration.")
                if snapshot["compiler"] in {"docling-pdf-clauses-0.1", "docling-pdf-clauses-0.2", "docling-pdf-clauses-0.3", "docling-pdf-clauses-0.4"} and "pdf_parser" not in snapshot:
                    raise ValueError("Docling parser configuration is missing.")
                expected_start = 0
                for number, page in enumerate(pages, 1):
                    start, end = page["chars"]
                    if (type(page["page"]) is not int or page["page"] != number or type(start) is not int or type(end) is not int or
                        start != expected_start or not start < end <= len(text) or not text[start:end].strip()):
                        raise ValueError("Invalid PDF page mapping.")
                    expected_start = end + 2
                    if number < len(pages) and text[end:end + 2] != "\n\n":
                        raise ValueError("Invalid PDF page mapping.")
                    if "regions" in page:
                        parser_config = snapshot.get("pdf_parser")
                        if (not isinstance(parser_config, dict) or parser_config.get("name") != "docling" or
                            not isinstance(page["regions"], list)):
                            raise ValueError("Invalid PDF source regions.")
                        page_size = page.get("size")
                        if page["regions"] and (
                            not isinstance(page_size, list) or len(page_size) != 2 or
                            any(type(value) not in {int, float} or not math.isfinite(value) or value <= 0 for value in page_size)
                        ):
                            raise ValueError("Invalid PDF source page size.")
                        for region in page["regions"]:
                            region_start, region_end = region["chars"]
                            bbox = region["bbox"]
                            if (region["page"] != number or type(region_start) is not int or type(region_end) is not int or
                                not start <= region_start < region_end <= end or region["page_size"] != page_size or
                                region["coord_origin"] not in {"TOPLEFT", "BOTTOMLEFT"} or
                                not isinstance(region["element"], str) or not region["element"] or
                                not isinstance(bbox, list) or len(bbox) != 4 or
                                any(type(value) not in {int, float} or not math.isfinite(value) for value in bbox) or
                                not (0 <= bbox[0] < bbox[2] <= page_size[0]) or
                                not (0 <= min(bbox[1], bbox[3]) < max(bbox[1], bbox[3]) <= page_size[1])):
                                raise ValueError("Invalid PDF source region.")
                if end != len(text):
                    raise ValueError("Invalid PDF page mapping.")
            if "blocks" in document:
                blocks = document["blocks"]
                inferred_format = document.get("format", "docx" if snapshot["compiler"] in {"docx-clauses-0.1", "docx-clauses-0.2", "docx-clauses-0.3"} else None)
                format_compiler_invalid = (inferred_format == "docx" and snapshot["compiler"] not in {"docx-clauses-0.1", "docx-clauses-0.2", "docx-clauses-0.3", "html-clauses-0.1"} or
                                           inferred_format == "html" and snapshot["compiler"] != "html-clauses-0.1")
                if (inferred_format not in {"docx", "html"} or format_compiler_invalid or
                    "pages" in document or not isinstance(blocks, list) or not blocks or
                    not isinstance(document.get("source_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", document["source_sha256"])):
                    raise ValueError("Invalid DOCX block mapping.")
                expected_start, seen_paths = 0, set()
                for block in blocks:
                    path, (start, end) = block["path"], block["chars"]
                    path_shape_invalid = (not isinstance(path, list) or not path or
                                          (inferred_format == "docx" and len(path) % 3 != 1) or
                                          any(type(part) is not int or part < 0 for part in path))
                    if (path_shape_invalid or
                        tuple(path) in seen_paths or type(start) is not int or type(end) is not int or
                        start != expected_start or not start < end <= len(text) or not text[start:end].strip()):
                        raise ValueError(f"Invalid {inferred_format.upper()} block mapping.")
                    seen_paths.add(tuple(path))
                    expected_start = end + 2
                    if block is not blocks[-1] and text[end:end + 2] != "\n\n":
                        raise ValueError(f"Invalid {inferred_format.upper()} block mapping.")
                if end != len(text):
                    raise ValueError(f"Invalid {inferred_format.upper()} block mapping.")
            documents[document_id] = text
            document_records[document_id] = document
        if "source_connector" in snapshot:
            connector = snapshot["source_connector"]
            connector_type = connector.get("type") if isinstance(connector, dict) else None
            s3_source_invalid = connector_type == "s3" and (
                not isinstance(connector.get("bucket"), str) or not connector["bucket"] or
                not isinstance(connector.get("prefix"), str) or not connector["prefix"].endswith("/")
            )
            zendesk_source_invalid = connector_type == "zendesk" and (
                not isinstance(connector.get("subdomain"), str) or
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", connector["subdomain"]) is None or
                (connector.get("locale") is not None and (
                    not isinstance(connector.get("locale"), str) or
                    re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*", connector["locale"]) is None
                ))
            )
            freshdesk_source_invalid = connector_type == "freshdesk" and (
                not isinstance(connector.get("subdomain"), str) or
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", connector["subdomain"]) is None
            )
            intercom_source_invalid = connector_type == "intercom" and connector.get("api_version") != "2.18"
            git_source_invalid = connector_type == "git" and not _valid_git_source_provenance(connector)
            connector_fields = {
                "s3": {"type", "bucket", "prefix", "objects"},
                "zendesk": {"type", "subdomain", "locale", "objects"},
                "freshdesk": {"type", "subdomain", "objects"},
                "intercom": {"type", "api_version", "objects"},
                "dashboard_upload": {"type", "objects"},
                "git": {"type", "repository", "ref", "commit_sha", "path_prefix", "objects"},
            }
            if (connector_type not in connector_fields or s3_source_invalid or zendesk_source_invalid or
                freshdesk_source_invalid or intercom_source_invalid or git_source_invalid or
                set(connector) != connector_fields.get(connector_type) or
                not isinstance(connector.get("objects"), list)):
                raise ValueError("Invalid source connector provenance.")
            source_objects: dict[str, dict[str, Any]] = {}
            source_external_ids: set[str] = set()
            for source_object in connector["objects"]:
                object_fields = {
                    "s3": {"document_id", "source_sha256", "size_bytes", "etag"},
                    "zendesk": {"document_id", "external_id", "source_sha256", "size_bytes", "updated_at"},
                    "freshdesk": {"document_id", "external_id", "source_sha256", "size_bytes",
                                  "updated_at", "category_id", "folder_id"},
                    "intercom": {"document_id", "external_id", "source_sha256", "size_bytes",
                                 "updated_at", "parent_ids"},
                    "dashboard_upload": {"document_id", "original_name", "source_sha256", "size_bytes"},
                    "git": {"document_id", "git_blob_oid", "source_sha256", "size_bytes"},
                }
                if (not isinstance(source_object, dict) or
                    set(source_object) - object_fields[connector_type] or
                    not {"document_id", "source_sha256", "size_bytes"}.issubset(source_object) or
                    not isinstance(source_object.get("document_id"), str) or
                    not source_object["document_id"] or
                    source_object["document_id"] in source_objects or
                    not isinstance(source_object.get("source_sha256"), str) or
                    not re.fullmatch(r"[0-9a-f]{64}", source_object["source_sha256"]) or
                    type(source_object.get("size_bytes")) is not int or source_object["size_bytes"] <= 0 or
                    (source_object.get("etag") is not None and not isinstance(source_object.get("etag"), str)) or
                    (connector_type == "zendesk" and (
                        not isinstance(source_object.get("external_id"), str) or
                        not source_object["external_id"].isdecimal() or
                        source_object["document_id"] != f"articles/{source_object['external_id']}.html" or
                        not isinstance(source_object.get("updated_at"), str) or not source_object["updated_at"]
                    )) or
                    (connector_type == "freshdesk" and (
                        not isinstance(source_object.get("external_id"), str) or
                        not source_object["external_id"].isdecimal() or
                        source_object["document_id"] != f"articles/{source_object['external_id']}.html" or
                        not isinstance(source_object.get("updated_at"), str) or not source_object["updated_at"] or
                        type(source_object.get("category_id")) is not int or source_object["category_id"] <= 0 or
                        type(source_object.get("folder_id")) is not int or source_object["folder_id"] <= 0
                    )) or
                    (connector_type == "intercom" and (
                        not isinstance(source_object.get("external_id"), str) or
                        re.fullmatch(r"[0-9]{1,64}", source_object["external_id"]) is None or
                        source_object["document_id"] != f"articles/{source_object['external_id']}.html" or
                        not isinstance(source_object.get("updated_at"), str) or
                        re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                                     source_object["updated_at"]) is None or
                        not isinstance(source_object.get("parent_ids"), list) or
                        any(type(parent_id) is not int or parent_id <= 0
                            for parent_id in source_object["parent_ids"])
                    )) or
                    (connector_type == "dashboard_upload" and (
                        not isinstance(source_object.get("original_name"), str) or
                        not source_object["original_name"] or len(source_object["original_name"]) > 256 or
                        "/" in source_object["original_name"] or "\\" in source_object["original_name"]
                    )) or
                    (connector_type == "git" and (
                        not isinstance(source_object.get("git_blob_oid"), str) or
                        re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", source_object["git_blob_oid"]) is None
                    ))):
                    raise ValueError("Invalid source connector object provenance.")
                if connector_type in {"zendesk", "freshdesk", "intercom"}:
                    external_id = source_object["external_id"]
                    if external_id in source_external_ids:
                        raise ValueError("Invalid source connector object provenance.")
                    source_external_ids.add(external_id)
                source_objects[source_object["document_id"]] = source_object
            if set(source_objects) != set(documents):
                raise ValueError("Source connector objects do not match the snapshot documents.")
            if any(
                "source_sha256" in document_records[document_id] and
                document_records[document_id]["source_sha256"] != source_object["source_sha256"]
                for document_id, source_object in source_objects.items()
            ):
                raise ValueError("Source connector hashes do not match the document source hashes.")
        clause_ids = set()
        for clause in snapshot["clauses"]:
            clause_id = clause["clause_id"]
            start, end = clause["chars"]
            source_text = documents[clause["document_id"]]
            if not isinstance(clause_id, str) or clause_id in clause_ids:
                raise ValueError("Invalid or duplicate clause ID.")
            if type(start) is not int or type(end) is not int or not (0 <= start < end <= len(source_text)):
                raise ValueError("Invalid clause source span.")
            if source_text[start:end] != clause["text"] or clause["content_hash"] != _hash(clause["text"]):
                raise ValueError("Clause text does not match its source span and content hash.")
            document = document_records[clause["document_id"]]
            if clause_id_format == "structural-path-v1":
                structural_path = clause.get("structural_path")
                identity_hash = clause.get("identity_hash")
                if (not isinstance(structural_path, list) or not structural_path or
                        any(not isinstance(part, str) or not part or "/" in part for part in structural_path) or
                        structural_path != _structural_path(document, start, end) or
                        not isinstance(identity_hash, str) or
                        identity_hash != _clause_identity_hash(clause["text"]) or
                        clause_id != _structural_clause_id(clause["document_id"], structural_path, identity_hash)):
                    raise ValueError("Clause ID does not match its verified structural path and identity hash.")
            elif "structural_path" in clause or "identity_hash" in clause:
                raise ValueError("Legacy clause ID metadata cannot contain structural identity fields.")
            if "pages" in document:
                if type(clause.get("page")) is not int or not any(page["page"] == clause["page"] and page["chars"][0] <= start < end <= page["chars"][1] for page in document["pages"]):
                    raise ValueError("Clause page does not match its source span.")
                if "source_regions" in clause:
                    regions = clause["source_regions"]
                    if not isinstance(regions, list) or not regions:
                        raise ValueError("Invalid clause PDF source regions.")
                    page = next(page for page in document["pages"] if page["page"] == clause["page"])
                    for region in regions:
                        region_start, region_end = region["chars"]
                        if (not page["chars"][0] <= region_start < region_end <= page["chars"][1] or
                            region_start >= end or start >= region_end or "page" in region or
                            not any({key: value for key, value in source_region.items() if key != "page"} == region
                                    for source_region in page.get("regions", []))):
                            raise ValueError("Clause PDF source region does not match its source span.")
            elif "page" in clause:
                raise ValueError("Plain text clause cannot have a PDF page.")
            elif "source_regions" in clause:
                raise ValueError("Plain text clause cannot have PDF source regions.")
            if "blocks" in document:
                path = clause.get("source_path")
                if (not isinstance(path, list) or any(type(part) is not int for part in path) or
                    not any(block["path"] == path and block["chars"][0] <= start < end <= block["chars"][1] for block in document["blocks"])):
                    raise ValueError("Clause path does not match its structural source span.")
            elif "source_path" in clause:
                raise ValueError("Non-DOCX clause cannot have a DOCX source path.")
            clause_ids.add(clause_id)
        if not documents or not clause_ids or snapshot["rules"]:
            raise ValueError("Expected documents, clauses and no compiled rules.")
    except (KeyError, TypeError, IndexError) as error:
        raise ValueError("Invalid draft snapshot structure.") from error
    return snapshot


def adjust_draft_clause_span(
    snapshot: dict[str, Any], rule_set: dict[str, Any], clause_id: str,
    start: int, end: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Adjust a clause's source span while preserving source and snapshot integrity.

    The extracted document text is immutable. The new clause must remain inside
    one PDF page or structural block and may not overlap another clause. All
    content hashes and IDs are rebuilt, and rule citations are remapped only
    when their exact source spans remain covered by the revised clause.
    """
    validate_draft_snapshot(snapshot)
    if not isinstance(rule_set, dict) or not isinstance(rule_set.get("rules"), list):
        raise ValueError("Expected a rule set with a rules array.")
    if not isinstance(clause_id, str) or not clause_id:
        raise ValueError("Clause ID must be a non-empty string.")
    if type(start) is not int or type(end) is not int:
        raise ValueError("Clause source offsets must be integers.")

    updated_snapshot = deepcopy(snapshot)
    clauses = updated_snapshot["clauses"]
    index = next((position for position, item in enumerate(clauses) if item.get("clause_id") == clause_id), None)
    if index is None:
        raise ValueError("Clause ID was not found in the draft snapshot.")
    clause = clauses[index]
    document = next(item for item in updated_snapshot["documents"] if item["document_id"] == clause["document_id"])
    source_text = document["text"]
    if not 0 <= start < end <= len(source_text) or not source_text[start:end].strip():
        raise ValueError("Clause span must select non-empty source text within the document.")
    for other_index, other in enumerate(clauses):
        if other_index != index and other["document_id"] == clause["document_id"]:
            other_start, other_end = other["chars"]
            if start < other_end and other_start < end:
                raise ValueError("Clause span overlaps another clause in the same document.")

    page = None
    if "pages" in document:
        page = next((item for item in document["pages"] if item["chars"][0] <= start < end <= item["chars"][1]), None)
        if page is None:
            raise ValueError("Clause span must remain within a single source page.")
    block = None
    if "blocks" in document:
        block = next((item for item in document["blocks"] if item["chars"][0] <= start < end <= item["chars"][1]), None)
        if block is None:
            raise ValueError("Clause span must remain within a single structural source block.")

    old_id = clause["clause_id"]
    text = source_text[start:end]
    content_hash = _hash(text)
    clause["text"] = text
    clause["chars"] = [start, end]
    clause["content_hash"] = content_hash
    if updated_snapshot.get("clause_id_format") == "structural-path-v1":
        clause["structural_path"] = _structural_path(document, start, end)
        clause["identity_hash"] = _clause_identity_hash(text)
        clause["clause_id"] = _structural_clause_id(
            clause["document_id"], clause["structural_path"], clause["identity_hash"],
        )
    else:
        clause["clause_id"] = f"{clause['document_id']}/{index + 1}#{content_hash}"
    if page is not None:
        clause["page"] = page["page"]
        regions = [
            {key: value for key, value in region.items() if key != "page"}
            for region in page.get("regions", [])
            if region["chars"][0] < end and start < region["chars"][1]
        ]
        if regions:
            clause["source_regions"] = regions
        else:
            clause.pop("source_regions", None)
    else:
        clause.pop("page", None)
        clause.pop("source_regions", None)
    if block is not None:
        clause["source_path"] = block["path"]
    else:
        clause.pop("source_path", None)

    updated_rules = deepcopy(rule_set)
    for rule in updated_rules["rules"]:
        if not isinstance(rule, dict) or not isinstance(rule.get("source"), list):
            continue
        for source in rule["source"]:
            if not isinstance(source, dict) or source.get("clause") != old_id:
                continue
            span = source.get("chars")
            if (not isinstance(span, list) or len(span) != 2 or type(span[0]) is not int or
                    type(span[1]) is not int or not start <= span[0] < span[1] <= end):
                raise ValueError("A rule citation falls outside the revised clause span.")
            source["clause"] = clause["clause_id"]
    for review in updated_rules.get("source_coverage_reviews", []):
        if isinstance(review, dict) and review.get("clause_id") == old_id:
            review["clause_id"] = clause["clause_id"]
            review["review"] = {"status": "proposed", "by": []}

    updated_snapshot.pop("snapshot_id", None)
    try:
        encoded = (rfc8785.dumps(updated_snapshot) if snapshot.get("snapshot_hash_format") == "RFC8785" else
                   json.dumps(updated_snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                              allow_nan=False).encode("utf-8"))
    except (rfc8785.CanonicalizationError, TypeError, ValueError) as error:
        raise ValueError("Edited snapshot cannot be represented as canonical JSON.") from error
    updated_snapshot["snapshot_id"] = f"sha256:{sha256(encoded).hexdigest()}"
    validate_draft_snapshot(updated_snapshot)
    return updated_snapshot, updated_rules


def read_draft_snapshot(path: Path) -> dict[str, Any]:
    """Read a local draft snapshot and check integrity."""
    value = load_json(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Draft snapshot root must be a JSON object.")
    return validate_draft_snapshot(value)
