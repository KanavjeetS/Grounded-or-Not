"""Local, layout-aware PDF text extraction through Docling.

This module is imported only when the Docling PDF parser is selected so the
small deterministic core can still be installed without its model stack.
"""

from __future__ import annotations

from hashlib import sha256
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

GRANITE_DOCLING_MODEL = "ibm-granite/granite-docling-258M"
GRANITE_DOCLING_REVISION = "cfc93c2fafd4b19bc7ea2f4206d4579d0ab9de6a"
LAYOUT_MODEL = "docling-project/docling-layout-heron"
LAYOUT_MODEL_REVISION = "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8"
TABLE_MODEL = "docling-project/docling-models"
TABLE_MODEL_REVISION = "v2.3.0"
OCR_ENGINE = "rapidocr"
OCR_BACKEND = "torch"
DEFAULT_OCR_LANGUAGE = "iso:en"


def docling_version() -> str:
    try:
        return version("docling")
    except PackageNotFoundError as error:
        raise RuntimeError("Docling package metadata is unavailable.") from error


def _new_converter(
    input_format: Any,
    converter_module: Any,
    pipeline_options: Any,
    *,
    artifacts_path: Path | None,
    granite: bool,
    ocr_language: str = DEFAULT_OCR_LANGUAGE,
) -> Any:
    if granite:
        vlm_module = import_module("docling.pipeline.vlm_pipeline")
        vlm_options = pipeline_options.VlmConvertOptions.from_preset("granite_docling")
        model_spec = vlm_options.model_spec
        if model_spec.default_repo_id != GRANITE_DOCLING_MODEL:
            raise RuntimeError("The Granite-Docling preset resolved to an unexpected model.")
        model_spec.revision = GRANITE_DOCLING_REVISION
        options = pipeline_options.VlmPipelineOptions(
            vlm_options=vlm_options,
            enable_remote_services=False,
        )
        if artifacts_path is not None:
            options.artifacts_path = str(artifacts_path)
        return converter_module.DocumentConverter(
            allowed_formats=[input_format.PDF],
            format_options={input_format.PDF: converter_module.PdfFormatOption(
                pipeline_options=options, pipeline_cls=vlm_module.VlmPipeline,
            )},
        )

    options = pipeline_options.PdfPipelineOptions()
    options.do_ocr = True
    options.do_table_structure = True
    # Keep optional enrichment and interactive-form models out of the local
    # policy compiler. Several of these models are not part of our pinned
    # artifact inventory and are not needed to preserve policy source text.
    options.extract_form_fields = False
    options.form_field_keying = "geometric"
    options.do_picture_classification = False
    options.do_picture_description = False
    options.do_chart_extraction = False
    options.do_code_enrichment = False
    options.do_formula_enrichment = False
    options.enable_remote_services = False
    options.ocr_options = pipeline_options.RapidOcrOptions(
        backend=OCR_BACKEND,
        lang=[ocr_language],
    )
    layout_spec = options.layout_options.model_spec
    if layout_spec.repo_id != LAYOUT_MODEL:
        raise RuntimeError("The Docling layout preset resolved to an unexpected model.")
    layout_spec.revision = LAYOUT_MODEL_REVISION
    if artifacts_path is not None:
        options.artifacts_path = str(artifacts_path)
    return converter_module.DocumentConverter(
        allowed_formats=[input_format.PDF],
        format_options={input_format.PDF: converter_module.PdfFormatOption(pipeline_options=options)},
    )


def _ocr_provenance(converter: Any, artifacts_path: Path | None) -> dict[str, Any]:
    """Describe the selected OCR engine and hash its resolved model files.

    Docling 2.157 exposes its initialized pipeline cache through
    ``_get_initialized_pipelines``. The application pins that Docling version;
    fail closed if the expected pipeline or RapidOCR model shape changes.
    """
    get_pipelines = getattr(converter, "_get_initialized_pipelines", None)
    if callable(get_pipelines):
        pipelines = get_pipelines().values()
    else:
        pipelines = getattr(converter, "initialized_pipelines", {}).values()
    ocr_models = [getattr(pipeline, "ocr_model", None) for pipeline in pipelines]
    ocr_model = next((model for model in ocr_models if model is not None), None)
    if ocr_model is None or type(ocr_model).__name__ != "RapidOcrModel":
        raise RuntimeError("Docling did not initialize the pinned RapidOCR model.")

    options = getattr(ocr_model, "options", None)
    if (options is None or getattr(options, "backend", None) != OCR_BACKEND or
            not isinstance(getattr(options, "lang", None), list) or
            len(options.lang) != 1):
        raise RuntimeError("Docling initialized OCR with an unexpected configuration.")

    reader = getattr(ocr_model, "reader", None)
    reader_config = getattr(reader, "cfg", None)
    model_root_value = getattr(getattr(reader_config, "Global", None), "model_root_dir", None)
    if artifacts_path is not None:
        model_root = artifacts_path / "RapidOcr"
    elif isinstance(model_root_value, (str, Path)):
        model_root = Path(model_root_value)
    else:
        raise RuntimeError("RapidOCR did not expose its model cache location.")

    try:
        rapidocr = import_module("docling.models.stages.ocr.rapid_ocr_model")
        engine = rapidocr._backend_to_engine_type(OCR_BACKEND)
        language_code = ocr_model.resolve_ocr_languages()[0]
        model_version = rapidocr._ppocr_version_for_code(language_code, OCR_BACKEND)
        resolved = rapidocr._rapidocr_artifacts(
            model_root,
            engine,
            model_version,
            language_code,
            model_size=options.model_size,
        )
    except (AttributeError, ImportError, KeyError, TypeError, ValueError) as error:
        raise RuntimeError("Unable to resolve the pinned RapidOCR model files.") from error

    files = sorted(
        {path for artifact in resolved.values() for path in artifact.files},
        key=lambda path: path.name,
    )
    present: list[dict[str, Any]] = []
    for path in files:
        if not path.is_file():
            continue
        digest = sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        present.append({"filename": path.name, "sha256": digest.hexdigest(), "size_bytes": path.stat().st_size})

    if len(present) == len(files):
        artifact_status = "complete"
    elif not present:
        artifact_status = "not_loaded"
    else:
        artifact_status = "partial"
    return {
        "engine": OCR_ENGINE,
        "backend": OCR_BACKEND,
        "language": options.lang[0],
        "language_code": language_code,
        "package_version": version("rapidocr"),
        "ppocr_version": model_version.value,
        "model_size": options.model_size,
        "artifact_status": artifact_status,
        "expected_model_artifact_count": len(files),
        "model_artifacts": present,
    }


def _source_scan_candidates(source: Path) -> list[int]:
    from pypdf import PdfReader

    reader = PdfReader(source)
    if reader.is_encrypted:
        raise ValueError("Encrypted PDF is not supported by Docling ingestion.")
    return [number for number, page in enumerate(reader.pages, 1) if not (page.extract_text() or "").strip()]


def _complex_table_pages(document: Any) -> list[int]:
    pages: set[int] = set()
    for page_number in sorted(document.pages):
        for item, _level in document.iterate_items(page_no=page_number):
            label = getattr(getattr(item, "label", None), "value", "")
            if label != "table":
                continue
            data = getattr(item, "data", None)
            if data is None:
                continue
            cells = getattr(data, "table_cells", [])
            has_spans = any(getattr(cell, "row_span", 1) > 1 or getattr(cell, "col_span", 1) > 1 for cell in cells)
            if getattr(data, "num_rows", 0) >= 8 or getattr(data, "num_cols", 0) >= 4 or has_spans:
                pages.add(page_number)
    return sorted(pages)


def _export_pages(document: Any) -> tuple[list[str], list[dict[str, Any]]]:
    page_numbers = sorted(document.pages)
    pages = [
        document.export_to_markdown(page_no=number, traverse_pictures=True, image_placeholder="").strip()
        for number in page_numbers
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


def extract_pdf_pages(
    source: Path, *, artifacts_path: Path | None = None, granite_fallback: bool = False,
    ocr_language: str = DEFAULT_OCR_LANGUAGE,
) -> tuple[list[str], list[dict[str, Any]], bool, dict[str, Any]]:
    """Convert a PDF locally and export page text with item source regions.

    Table structure and local OCR are enabled explicitly. Remote services stay
    disabled. When requested, Granite-Docling runs a second local pass if the
    PDF has a page with no embedded text or a heuristic-complex table.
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
    converter = _new_converter(input_format, converter_module, pipeline_options,
                               artifacts_path=artifacts_path, granite=False,
                               ocr_language=ocr_language)
    document: Any = converter.convert(source).document
    ocr_provenance = _ocr_provenance(converter, artifacts_path)
    scan_candidates = _source_scan_candidates(source) if granite_fallback else []
    complex_tables = _complex_table_pages(document) if granite_fallback else []
    used_granite = bool(scan_candidates or complex_tables)
    if used_granite:
        try:
            converter = _new_converter(input_format, converter_module, pipeline_options,
                                       artifacts_path=artifacts_path, granite=True)
        except (ImportError, KeyError, ValueError) as error:
            raise RuntimeError("Granite-Docling fallback is unavailable in this Docling installation.") from error
        document = converter.convert(source).document
    pages, regions = _export_pages(document)
    return pages, regions, used_granite, ocr_provenance
