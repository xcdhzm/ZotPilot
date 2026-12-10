"""Offline EPUB text reflow through PyMuPDF Story."""
import os
import posixpath
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import unquote

import pymupdf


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
            root = ET.fromstring(book.read(chapter_path))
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
