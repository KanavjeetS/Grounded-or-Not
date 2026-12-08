"""Extract ordered body paragraphs from a DOCX, including nested table cells."""

from io import BytesIO
from typing import Any
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError  # type: ignore[import-untyped]


def extract_docx(source: bytes, name: str) -> tuple[str, list[dict[str, Any]]]:
    """Return extracted body text and zero-based structural paths for its blocks."""
    try:
        document = Document(BytesIO(source))
        if document.element.body.xpath('.//w:gridSpan | .//w:vMerge | .//w:gridBefore | .//w:gridAfter'):
            raise ValueError(f"DOCX tables with merged or omitted cells require manual review: {name}")
        items: list[tuple[list[int], str]] = []

        def walk(container: Any, path: list[int]) -> None:
            for index, item in enumerate(container.iter_inner_content()):
                location = path + [index]
                if isinstance(item, Paragraph):
                    if item.text.strip():
                        items.append((location, item.text))
                elif isinstance(item, Table):
                    for row_index, row in enumerate(item.rows):
                        for column_index, cell in enumerate(row.cells):
                            walk(cell, location + [row_index, column_index])
        walk(document, [])
    except (PackageNotFoundError, BadZipFile, XMLSyntaxError, KeyError, OSError, EOFError) as error:
        raise ValueError(f"Unable to extract DOCX body text: {name}") from error
    if not items:
        raise ValueError(f"DOCX contains no extractable body text: {name}")
    ranges: list[dict[str, Any]] = []
    offset = 0
    for path, text in items:
        ranges.append({"path": path, "chars": [offset, offset + len(text)]})
        offset += len(text) + 2
    return "\n\n".join(text for _, text in items), ranges
