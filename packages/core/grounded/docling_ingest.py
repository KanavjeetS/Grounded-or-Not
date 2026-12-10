"""Local, layout-aware PDF text extraction through Docling.

This module is imported only when the Docling PDF parser is selected so the
small deterministic core can still be installed without its model stack.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any


def extract_pdf_pages(source: Path, *, artifacts_path: Path | None = None) -> list[str]:
    """Convert a PDF locally and export each page in reading order.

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
        return []
    pages = [
        document.export_to_markdown(
            page_no=page_number, traverse_pictures=True, image_placeholder=""
        ).strip()
        for page_number in page_numbers
    ]
    return pages
