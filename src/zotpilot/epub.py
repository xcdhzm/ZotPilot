"""Offline EPUB text reflow through PyMuPDF Story."""
import html.entities
import os
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import unquote

import pymupdf

_XML_PREDEFINED = {"amp", "lt", "gt", "quot", "apos"}


def _replace_named_entities(text: str) -> str:
    """Make HTML4/XHTML named entities parseable without loading a DTD."""
    def replace(match: re.Match) -> str:
        name = match.group(1)
        if name in _XML_PREDEFINED:
            return match.group(0)
        codepoint = html.entities.name2codepoint.get(name)
        if codepoint is not None:
            return chr(codepoint)
        value = html.entities.html5.get(name + ";")
        return value if value else "�"

    return re.sub(r"&([A-Za-z][A-Za-z0-9]+);", replace, text)


def epub_to_pdf(epub_path: Path, out_path: Path | None = None) -> Path:
    """Render XHTML bodies in OPF spine order to an A4 PDF.

    The caller owns the returned file. EPUB assets are never extracted to disk,
    and remote resources are not fetched. Unsupported/empty books fail clearly.
    """
    with zipfile.ZipFile(epub_path) as book:
        container = ET.fromstring(book.read("META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None:
            raise ValueError("EPUB container has no rootfile")
        opf_path = rootfile.attrib["full-path"]
        package = ET.fromstring(book.read(opf_path))
        manifest = {item.attrib["id"]: item.attrib for item in package.findall("./{*}manifest/{*}item")}
        chapters = []
        for ref in package.findall("./{*}spine/{*}itemref"):
            item = manifest[ref.attrib["idref"]]
            if item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                continue
            href = unquote(item["href"].split("#", 1)[0])
            chapter_path = posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), href))
            chapter = book.read(chapter_path).decode("utf-8", errors="replace")
            root = ET.fromstring(_replace_named_entities(chapter))
            # Story accepts HTML, not XML namespaces. Preserve text and basic markup.
            for element in root.iter():
                element.tag = element.tag.rsplit("}", 1)[-1]
            body = root.find("body")
            if body is not None:
                chapters.append("<section>" + ET.tostring(body, encoding="unicode") + "</section>")
        if not chapters:
            raise ValueError("EPUB spine has no readable XHTML chapters")

    temporary = out_path is None
    if temporary:
        fd, name = tempfile.mkstemp(prefix="zotpilot-epub-", suffix=".pdf")
        os.close(fd)
        out_path = Path(name)
    else:
        out_path = Path(out_path)
    try:
        story = pymupdf.Story(html="<html><body>" + "".join(chapters) + "</body></html>")
        page = pymupdf.paper_rect("a4")
        content = page + (36, 36, -36, -36)
        writer = pymupdf.DocumentWriter(str(out_path))
        try:
            story.write(writer, lambda _rect_num, _filled: (page, content, None))
        finally:
            writer.close()
    except BaseException:
        if temporary:
            out_path.unlink(missing_ok=True)
        raise
    return out_path
