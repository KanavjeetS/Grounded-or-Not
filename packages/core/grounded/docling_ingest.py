"""Local, layout-aware PDF text extraction through Docling.

This module is imported only when the Docling PDF parser is selected so the
small deterministic core can still be installed without its model stack.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any


def extract_pdf_pages(source: Path, *, artifacts_path: Path | None = None) -> tuple[list[str], list[dict[str, Any]]]:
    """Convert a PDF locally and export page text with item source regions.

    Table structure and local OCR are enabled explicitly. Remote services stay
    disabled; model artifacts may be supplied from a pre-fetched local folder.
    """
    try:
        base_models = import_module("docling.datamodel.base_models")
        pipeline_options = import_module("docling.datamodel.pipeline_options")
        converter_module = import_module("docling.document_converter")
    except ImportError as error:
        raise RuntimeError(
            "Docling PDF parsing requires the 'ingest' extra; install with "
            "`uv sync --extra ingest`."
        ) from error

    input_format = base_models.InputFormat
    pipeline_options_class = pipeline_options.PdfPipelineOptions
    converter_class = converter_module.DocumentConverter
    format_option_class = converter_module.PdfFormatOption
    options = pipeline_options_class()
    options.do_ocr = True
    options.do_table_structure = True
    options.enable_remote_services = False
    if artifacts_path is not None:
        options.artifacts_path = str(artifacts_path)
    converter = converter_class(
        allowed_formats=[input_format.PDF],
        format_options={input_format.PDF: format_option_class(pipeline_options=options)},
    )
    result = converter.convert(source)
    document: Any = result.document
    page_numbers = sorted(document.pages)
    if not page_numbers:
        return [], []
    pages = [
        document.export_to_markdown(
            page_no=page_number, traverse_pictures=True, image_placeholder=""
        ).strip()
        for page_number in page_numbers
    ]
    regions: list[dict[str, Any]] = []
    for page_number, page_text in zip(page_numbers, pages):
        page = document.pages[page_number]
        page_size = [float(page.size.width), float(page.size.height)]
        cursor = 0
        for item, _level in document.iterate_items(page_no=page_number, traverse_pictures=True):
            item_text = getattr(item, "text", None)
            if not isinstance(item_text, str) or not item_text:
                export = getattr(item, "export_to_markdown", None)
                if callable(export):
                    try:
                        item_text = export(doc=document)
                    except (TypeError, ValueError):
                        continue
            if not isinstance(item_text, str) or not item_text:
                continue
            start = page_text.find(item_text, cursor)
            if start < 0:
                continue
            end = start + len(item_text)
            cursor = end
            for provenance in getattr(item, "prov", []):
                if provenance.page_no != page_number:
                    continue
                box = provenance.bbox
                origin = getattr(box.coord_origin, "value", str(box.coord_origin))
                regions.append({
                    "page": page_number,
                    "chars": [start, end],
                    "bbox": [float(box.l), float(box.t), float(box.r), float(box.b)],
                    "coord_origin": origin,
                    "page_size": page_size,
                    "element": getattr(getattr(item, "label", None), "value", "unknown"),
                })
    return pages, regions
