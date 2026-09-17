"""Bounded parsing and Chinese DOCX rendering for common research files."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO
import json
import os
from pathlib import PurePosixPath
import re
import zipfile
from typing import Any


MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
MAX_ZIP_MEMBERS = 2_000
MAX_ZIP_UNCOMPRESSED = 100 * 1024 * 1024


class DocumentParseError(ValueError):
    """A user-readable, non-sensitive document parsing error."""


def _zip_guard(data: bytes, *, filename: str) -> None:
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_MEMBERS:
                raise DocumentParseError(f"{filename}: archive has too many members")
            total = 0
            for info in infos:
                name = PurePosixPath(info.filename)
                if info.filename.startswith("/") or ".." in name.parts:
                    raise DocumentParseError(f"{filename}: archive contains a path escape")
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise DocumentParseError(f"{filename}: archive contains a symbolic link")
                total += info.file_size
                if total > MAX_ZIP_UNCOMPRESSED:
                    raise DocumentParseError(f"{filename}: archive expands beyond the size limit")
                if info.compress_size and info.file_size / info.compress_size > 200:
                    raise DocumentParseError(f"{filename}: suspicious compression ratio")
    except zipfile.BadZipFile as exc:
        raise DocumentParseError(f"{filename}: corrupt ZIP document") from exc


def _decode_text(data: bytes, filename: str) -> str:
    for encoding in ("utf-8-sig", "utf-16", "gb18030", "latin-1"):
        try:
            text = data.decode(encoding)
            if "\x00" in text[:1000] and encoding != "utf-16":
                continue
            return text
        except UnicodeDecodeError:
            pass
    raise DocumentParseError(f"{filename}: unsupported text encoding")


def _parse_bibtex(text: str) -> str:
    entries = []
    for match in re.finditer(r"@([A-Za-z]+)\s*\{([^,]+),(.*?)\n\}", text, flags=re.S):
        typ, key, body = match.groups()
        fields = {}
        for field, value in re.findall(r"([A-Za-z][\w-]*)\s*=\s*[\{\"](.*?)[\}\"]\s*,?\s*(?=\w+\s*=|$)", body, flags=re.S):
            fields[field.lower()] = re.sub(r"\s+", " ", value).strip()
        entries.append({"type": typ, "key": key.strip(), **fields})
    return "\n".join("; ".join(f"{k}: {v}" for k, v in entry.items()) for entry in entries) or text.strip()


def _parse_csv(data: bytes, filename: str) -> tuple[str, dict[str, Any]]:
    text = _decode_text(data, filename)
    reader = csv.reader(StringIO(text))
    rows = list(reader)
    out = "\n".join("\t".join(row) for row in rows)
    return out, {"rows": len(rows), "columns": max((len(row) for row in rows), default=0)}


def _parse_xlsx(data: bytes, filename: str) -> tuple[str, dict[str, Any]]:
    _zip_guard(data, filename=filename)
    try:
        import openpyxl
        workbook = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise DocumentParseError(f"{filename}: cannot parse XLSX") from exc
    sheets: list[str] = []
    chunks: list[str] = []
    rows = 0
    try:
        for sheet in workbook.worksheets:
            sheets.append(sheet.title)
            chunks.append(f"## {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                values = ["" if value is None else str(value) for value in row]
                chunks.append("\t".join(values))
                rows += 1
                if sum(len(chunk) for chunk in chunks) > MAX_TEXT_CHARS:
                    raise DocumentParseError(f"{filename}: extracted text exceeds the limit")
    finally:
        workbook.close()
    return "\n".join(chunks), {"sheets": sheets, "rows": rows}


def parse_document(data: bytes, filename: str) -> dict[str, Any]:
    """Parse a supported document without executing embedded content."""

    if not isinstance(data, (bytes, bytearray)):
        raise DocumentParseError("document data must be bytes")
    if not filename or "\x00" in filename:
        raise DocumentParseError("filename is invalid")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise DocumentParseError("document exceeds the size limit")
    ext = os.path.splitext(filename.lower())[1]
    metadata: dict[str, Any] = {"filename": os.path.basename(filename), "locator": "text offsets"}
    if ext in {".md", ".markdown", ".txt", ".text", ".py"}:
        content = _decode_text(bytes(data), filename)
        kind, read_scope = ("markdown", "full") if ext in {".md", ".markdown"} else ("text", "full")
        metadata["execution"] = "never"
    elif ext == ".json":
        content = _decode_text(bytes(data), filename)
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            raise DocumentParseError(f"{filename}: invalid JSON") from exc
        kind, read_scope = "json", "full"
        metadata["execution"] = "never"
    elif ext in {".bib", ".bibtex"}:
        text = _decode_text(bytes(data), filename)
        content, kind, read_scope = _parse_bibtex(text), "bibtex", "full"
    elif ext in {".csv", ".tsv"}:
        if ext == ".tsv":
            text = _decode_text(bytes(data), filename)
            reader = csv.reader(StringIO(text), delimiter="\t")
            rows = list(reader)
            content = "\n".join("\t".join(row) for row in rows)
            extra = {"rows": len(rows), "columns": max((len(row) for row in rows), default=0), "delimiter": "\t"}
        else:
            content, extra = _parse_csv(bytes(data), filename)
        metadata.update(extra)
        kind, read_scope = ("tsv", "full") if ext == ".tsv" else ("csv", "full")
    elif ext == ".xlsx":
        content, extra = _parse_xlsx(bytes(data), filename)
        metadata.update(extra)
        kind, read_scope = "xlsx", "full"
    elif ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(data), strict=True)
            if len(reader.pages) > 500:
                raise DocumentParseError("PDF has too many pages")
            pages = []
            empty_pages = []
            page_lengths = []
            for page_number, page in enumerate(reader.pages, start=1):
                page_text = page.extract_text() or ""
                pages.append(page_text)
                page_lengths.append(len(page_text))
                if not page_text.strip():
                    empty_pages.append(page_number)
                if sum(len(page_text) for page_text in pages) > MAX_TEXT_CHARS:
                    raise DocumentParseError("PDF extracted text exceeds the limit")
            content = "\n\n".join(pages)
            metadata.update({
                "page_count": len(reader.pages),
                "locator": "page and text offsets",
                "page_text_lengths": page_lengths,
                "empty_pages": empty_pages,
                "ocr": False,
                "text_extraction": "pypdf",
            })
            if len(empty_pages) == len(reader.pages):
                read_scope = "metadata"
            elif empty_pages:
                read_scope = "excerpt"
            else:
                read_scope = "full"
            kind = "pdf"
        except DocumentParseError:
            raise
        except Exception as exc:
            raise DocumentParseError(f"{filename}: corrupt or unsupported PDF") from exc
    elif ext == ".docx":
        _zip_guard(bytes(data), filename=filename)
        try:
            from docx import Document
            document = Document(BytesIO(data))
            chunks = [paragraph.text for paragraph in document.paragraphs]
            for table in document.tables:
                chunks.append("\n".join("\t".join(cell.text for cell in row.cells) for row in table.rows))
            content = "\n".join(chunks)
            if len(content) > MAX_TEXT_CHARS:
                raise DocumentParseError("DOCX extracted text exceeds the limit")
            metadata.update({"paragraphs": len(document.paragraphs), "tables": len(document.tables)})
            kind, read_scope = "docx", "full"
        except DocumentParseError:
            raise
        except Exception as exc:
            raise DocumentParseError(f"{filename}: corrupt or unsupported DOCX") from exc
    else:
        raise DocumentParseError(f"unsupported document format: {ext or 'unknown'}")
    if len(content) > MAX_TEXT_CHARS:
        raise DocumentParseError("document text exceeds the limit")
    metadata["content_chars"] = len(content)
    return {"content": content, "kind": kind, "read_scope": read_scope, "metadata": metadata}


def render_docx(markdown: str) -> bytes:
    """Render simple Markdown headings, paragraphs, lists, and tables to DOCX."""

    if not isinstance(markdown, str):
        raise ValueError("markdown must be a string")
    if len(markdown) > MAX_TEXT_CHARS:
        raise ValueError("markdown exceeds the size limit")
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt
    except Exception as exc:
        raise RuntimeError("python-docx is unavailable") from exc
    document = Document()
    style = document.styles["Normal"]
    style.font.name = "等线"
    style.font.size = Pt(10.5)
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            document.add_heading(heading.group(2).strip(), level=min(len(heading.group(1)), 6))
            i += 1
            continue
        if line.lstrip().startswith("|") and i + 1 < len(lines) and "|" in lines[i + 1]:
            table_lines = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                cells = [cell.strip() for cell in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
                    table_lines.append(cells)
                i += 1
            if table_lines:
                table = document.add_table(rows=len(table_lines), cols=max(len(row) for row in table_lines))
                table.style = "Table Grid"
                for r, row in enumerate(table_lines):
                    for c, value in enumerate(row):
                        table.cell(r, c).text = value
            continue
        bullet = re.match(r"^\s*[-*+]\s+(.*)$", line)
        if bullet:
            document.add_paragraph(bullet.group(1), style="List Bullet")
        else:
            paragraph = document.add_paragraph(line)
            paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
        i += 1
    output = BytesIO()
    document.save(output)
    return output.getvalue()
