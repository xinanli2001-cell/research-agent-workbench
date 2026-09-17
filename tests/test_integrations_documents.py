from __future__ import annotations

from io import BytesIO
import zipfile

import pytest

from server.integrations.documents import DocumentParseError, parse_document, render_docx


def test_parse_text_markdown_csv_and_bibtex():
    assert parse_document("# 标题\n正文".encode(), "note.md")["kind"] == "markdown"
    csv_result = parse_document("a,b\n1,2\n".encode(), "data.csv")
    assert csv_result["metadata"]["rows"] == 2
    bib = parse_document(b"@article{key,\n title={A paper},\n year={2024}\n}\n", "refs.bib")
    assert "key" in bib["content"]


def test_parse_safe_source_json_and_tsv_without_execution():
    source = parse_document(b"print('must not run')\n", "analysis.py")
    assert source["kind"] == "text"
    assert source["metadata"]["execution"] == "never"
    assert parse_document(b'{"ok": true}', "metadata.json")["kind"] == "json"
    tsv = parse_document(b"a\tb\n1\t2\n", "table.tsv")
    assert tsv["kind"] == "tsv"
    assert tsv["metadata"]["delimiter"] == "\t"
    with pytest.raises(DocumentParseError, match="invalid JSON"):
        parse_document(b"not json", "bad.json")


def test_render_docx_is_valid_and_preserves_chinese():
    raw = render_docx("# 研究摘要\n\n|列|值|\n|---|---|\n|x|1|")
    assert raw[:2] == b"PK"
    parsed = parse_document(raw, "output.docx")
    assert "研究摘要" in parsed["content"]
    assert "列" in parsed["content"]


def test_corrupt_pdf_and_unsupported_format_are_readable_errors():
    with pytest.raises(DocumentParseError, match="corrupt or unsupported PDF"):
        parse_document(b"%PDF-not-real", "bad.pdf")
    with pytest.raises(DocumentParseError, match="unsupported document format"):
        parse_document(b"x", "binary.exe")


def test_scanned_or_empty_pdf_is_metadata_scoped():
    from pypdf import PdfWriter

    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.write(output)
    parsed = parse_document(output.getvalue(), "scan.pdf")
    assert parsed["read_scope"] == "metadata"
    assert parsed["metadata"]["empty_pages"] == [1]
    assert parsed["metadata"]["ocr"] is False


def test_zipbomb_and_path_escape_rejected():
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("../evil.txt", "x")
    with pytest.raises(DocumentParseError, match="path escape"):
        parse_document(output.getvalue(), "bad.docx")

    huge = BytesIO()
    with zipfile.ZipFile(huge, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/sharedStrings.xml", "x" * (2_000_000))
    with pytest.raises(DocumentParseError, match="compression ratio|expands"):
        parse_document(huge.getvalue(), "bad.xlsx")
