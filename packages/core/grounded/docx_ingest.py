"""Extract body, header, footer, and footnote paragraphs with source paths."""

from io import BytesIO
from typing import Any
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError  # type: ignore[import-untyped]

from lxml import etree  # type: ignore[import-untyped]

_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_WORD_NAMESPACES = {"w": _WORD_NS}
_TRACKED_CHANGE_TAGS = {
    "ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange", "tblPrChange", "trPrChange",
    "tcPrChange", "sectPrChange", "numberingChange", "commentRangeStart", "commentRangeEnd",
    "commentReference", "customXmlDelRangeStart", "customXmlDelRangeEnd", "customXmlInsRangeStart",
    "customXmlInsRangeEnd",
}
_UNSUPPORTED_EMBEDDING_TAGS = {"drawing", "pict", "object", "oleObject", "altChunk", "txbxContent"}
_UNSUPPORTED_TABLE_TAGS = {"gridSpan", "vMerge", "gridBefore", "gridAfter"}


def _reject_unsupported_content(element: Any, name: str) -> None:
    """Refuse DOCX story content that the text extractor cannot represent."""
    tracked_tags = {f"{{{_WORD_NS}}}{tag}" for tag in _TRACKED_CHANGE_TAGS}
    embedded_tags = {f"{{{_WORD_NS}}}{tag}" for tag in _UNSUPPORTED_EMBEDDING_TAGS}
    table_tags = {f"{{{_WORD_NS}}}{tag}" for tag in _UNSUPPORTED_TABLE_TAGS}
    for node in element.iter():
        if node.tag in tracked_tags:
            raise ValueError(f"DOCX contains tracked changes or comments requiring manual review: {name}")
        if node.tag in embedded_tags:
            raise ValueError(f"DOCX contains drawings or embedded content requiring manual review: {name}")
        if node.tag in table_tags:
            raise ValueError(f"DOCX tables with merged or omitted cells require manual review: {name}")


def _footnote_items(
    source: bytes, name: str, body_block_count: int, referenced_ids: set[int]
) -> list[tuple[list[int], str]]:
    """Extract numbered footnote paragraphs from the package's notes part."""
    try:
        with ZipFile(BytesIO(source)) as package:
            if any(part in package.namelist() for part in ("word/comments.xml", "word/commentsExtended.xml")):
                raise ValueError(f"DOCX contains comments requiring manual review: {name}")
            try:
                xml = package.read("word/footnotes.xml")
            except KeyError:
                if referenced_ids:
                    raise ValueError(f"DOCX footnote references have no footnotes part: {name}")
                return []
        root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
        _reject_unsupported_content(root, name)
    except (BadZipFile, XMLSyntaxError, OSError, EOFError) as error:
        raise ValueError(f"Unable to extract DOCX footnotes: {name}") from error

    result: list[tuple[list[int], str]] = []
    seen_ids: set[int] = set()
    for footnote in root.xpath("./w:footnote", namespaces=_WORD_NAMESPACES):
        note_type = footnote.get(f"{{{_WORD_NS}}}type")
        raw_id = footnote.get(f"{{{_WORD_NS}}}id")
        try:
            footnote_id = int(raw_id) if raw_id is not None else 0
        except ValueError as error:
            raise ValueError(f"DOCX contains a footnote with an invalid ID: {name}") from error
        # Word reserves zero and negative IDs for separator and continuation records.
        if note_type is not None or footnote_id <= 0:
            continue
        if footnote_id in seen_ids:
            raise ValueError(f"DOCX contains duplicate footnote IDs: {name}")
        seen_ids.add(footnote_id)
        if footnote_id not in referenced_ids:
            continue
        paragraphs = footnote.xpath("./w:p", namespaces=_WORD_NAMESPACES)
        for paragraph_index, element in enumerate(paragraphs):
            text_parts: list[str] = []
            for child in element.iter():
                if child.tag == f"{{{_WORD_NS}}}t":
                    text_parts.append(child.text or "")
                elif child.tag == f"{{{_WORD_NS}}}tab":
                    text_parts.append("\t")
                elif child.tag in {f"{{{_WORD_NS}}}br", f"{{{_WORD_NS}}}cr"}:
                    text_parts.append("\n")
            text = "".join(text_parts)
            if text.strip():
                # The first index is a sentinel just beyond the body's top-level blocks.
                # The following indexes identify the Word footnote ID and its paragraph.
                result.append(([body_block_count, footnote_id, 0, paragraph_index], text))
    missing_ids = referenced_ids - seen_ids
    if missing_ids:
        raise ValueError(f"DOCX references missing footnote IDs {sorted(missing_ids)}: {name}")
    return result


def extract_docx(source: bytes, name: str) -> tuple[str, list[dict[str, Any]]]:
    """Return extracted body text and zero-based structural paths for its blocks."""
    try:
        document = Document(BytesIO(source))
        _reject_unsupported_content(document.element.body, name)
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
        body_block_count = sum(1 for _ in document.iter_inner_content())

        # Story content is appended after body content. The reserved second path
        # component (zero) distinguishes these locations from positive footnote
        # IDs while keeping the DOCX block path shape stable.
        seen_story_parts: set[str] = set()
        for section_index, section in enumerate(document.sections):
            stories = (section.header, section.first_page_header, section.even_page_header,
                       section.footer, section.first_page_footer, section.even_page_footer)
            for story_index, story in enumerate(stories):
                _reject_unsupported_content(story._element, name)
                part_name = str(story.part.partname)
                if part_name in seen_story_parts:
                    continue
                seen_story_parts.add(part_name)
                story_path = [body_block_count, 0, section_index * len(stories) + story_index]
                walk(story, story_path)
        try:
            referenced_ids = {
                int(value)
                for value in document.element.body.xpath('.//w:footnoteReference/@w:id')
            }
        except ValueError as error:
            raise ValueError(f"DOCX contains a footnote reference with an invalid ID: {name}") from error
        items.extend(_footnote_items(source, name, body_block_count, referenced_ids))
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
