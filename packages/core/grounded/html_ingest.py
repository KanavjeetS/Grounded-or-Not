"""Extract visible text blocks from HTML into deterministic source locations."""

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from typing import Any


_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_IGNORED = {"script", "style", "noscript", "template", "svg", "math", "canvas"}
_BLOCKS = {
    "address", "article", "blockquote", "body", "caption", "dd", "div", "dt", "figcaption", "h1", "h2", "h3", "h4",
    "h5", "h6", "li", "main", "p", "pre", "section", "summary", "td", "th",
}


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str | None] = field(default_factory=dict)
    children: list["_Node | str"] = field(default_factory=list)
    hidden: bool = False


class _TreeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#document")
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        style = (attributes.get("style") or "").lower().replace(" ", "")
        hidden = ("hidden" in attributes or (attributes.get("aria-hidden") or "").lower() == "true"
                  or "display:none" in style or "visibility:hidden" in style)
        node = _Node(tag.lower(), attributes, hidden=hidden or self.stack[-1].hidden or tag.lower() in _IGNORED)
        self.stack[-1].children.append(node)
        if tag.lower() not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def extract_html(source: bytes, name: str) -> tuple[str, list[dict[str, Any]]]:
    """Return normalized policy text and element-index paths to extracted blocks."""
    try:
        text = source.decode("utf-8-sig")
        parser = _TreeParser()
        parser.feed(text)
        parser.close()
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"Unable to parse UTF-8 HTML: {name}") from error

    blocks: list[tuple[list[int], str]] = []

    def own_text(node: _Node) -> str:
        pieces: list[str] = []
        def collect(child: _Node | str) -> None:
            if isinstance(child, str):
                pieces.append(child)
            elif not child.hidden and child.tag not in _BLOCKS:
                for grandchild in child.children:
                    collect(grandchild)
        for child in node.children:
            collect(child)
        return re.sub(r"\s+", " ", "".join(pieces)).strip()

    def walk(node: _Node, path: list[int]) -> None:
        if node.hidden:
            return
        if node.tag in _BLOCKS:
            value = own_text(node)
            if value:
                blocks.append((path, value))
        element_index = 0
        for child in node.children:
            if isinstance(child, _Node):
                walk(child, path + [element_index])
                element_index += 1

    walk(parser.root, [])
    if not blocks:
        raise ValueError(f"HTML contains no extractable policy text: {name}")
    ranges: list[dict[str, Any]] = []
    offset = 0
    for path, value in blocks:
        ranges.append({"path": path, "chars": [offset, offset + len(value)]})
        offset += len(value) + 2
    return "\n\n".join(value for _, value in blocks), ranges
