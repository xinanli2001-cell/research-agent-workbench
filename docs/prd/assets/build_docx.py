#!/usr/bin/env python3
"""Build a styled DOCX from the PRD Markdown source.

The converter deliberately keeps the Markdown grammar small and predictable:
headings (H1-H3), paragraphs, bold text, inline code, links, lists, and pipe
tables. It does not rewrite source prose; Markdown markers become formatting.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path
from typing import Iterable, Sequence

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Inches, Pt, RGBColor


PAGE_WIDTH = 8.5
PAGE_HEIGHT = 11.0
MARGIN = 0.75
BODY_SIZE = 11
FONT_NAME = "STSong"
MONO_FONT_NAME = "Menlo"
BLACK = "000000"
TABLE_HEADER = "17365D"
TABLE_ALT = "F2F2F2"
TABLE_WHITE = "FFFFFF"
TABLE_BORDER = "D9D9D9"

HEADING_RE = re.compile(r"^(#{1,3})[ \t]+(.+?)\s*#*\s*$")
UL_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<marker>[-+*])[ \t]+(?P<text>.+?)\s*$")
OL_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<marker>\d+[.)])[ \t]+(?P<text>.+?)\s*$")
TABLE_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)
INLINE_RE = re.compile(
    r"\*\*(.+?)\*\*"
    r"|__(.+?)__"
    r"|`([^`]+)`"
    r"|\[([^\]]+)\]\(([^)\s]+)(?:\s+[\"'][^)]*[\"'])?\)"
)


def _set_rfonts(rpr, font_name: str) -> None:
    rfonts = rpr.rFonts
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        rfonts.set(qn(f"w:{key}"), font_name)


def _set_run_font(run, font_name: str = FONT_NAME, size: float | None = BODY_SIZE) -> None:
    run.font.name = font_name
    if size is not None:
        run.font.size = Pt(size)
    run.font.color.rgb = RGBColor.from_string(BLACK)
    _set_rfonts(run._element.get_or_add_rPr(), font_name)


def _set_style_font(style, font_name: str = FONT_NAME, size: float = BODY_SIZE, bold: bool | None = None) -> None:
    style.font.name = font_name
    style.font.size = Pt(size)
    style.font.color.rgb = RGBColor.from_string(BLACK)
    if bold is not None:
        style.font.bold = bold
    _set_rfonts(style._element.get_or_add_rPr(), font_name)


def _set_paragraph_spacing(
    paragraph,
    before: float | None = None,
    after: float | None = None,
    line: float | None = None,
) -> None:
    fmt = paragraph.paragraph_format
    if before is not None:
        fmt.space_before = Pt(before)
    if after is not None:
        fmt.space_after = Pt(after)
    if line is not None:
        fmt.line_spacing = line
        fmt.line_spacing_rule = WD_LINE_SPACING.MULTIPLE
    fmt.keep_together = False


def _configure_styles(doc: Document) -> None:
    styles = doc.styles
    normal = styles["Normal"]
    _set_style_font(normal, size=BODY_SIZE)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.line_spacing_rule = WD_LINE_SPACING.MULTIPLE

    title = styles["Title"]
    _set_style_font(title, size=20, bold=True)
    title_ppr = title._element.get_or_add_pPr()
    title_border = title_ppr.find(qn("w:pBdr"))
    if title_border is not None:
        title_ppr.remove(title_border)
    title.paragraph_format.space_before = Pt(0)
    title.paragraph_format.space_after = Pt(14)
    title.paragraph_format.keep_with_next = True

    for name, size, before, after in (
        ("Heading 1", 16, 14, 7),
        ("Heading 2", 14, 12, 5),
        ("Heading 3", 12, 10, 4),
    ):
        style = styles[name]
        _set_style_font(style, size=size, bold=True)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True
        style.paragraph_format.keep_together = False

    if "PRD Inline Code" in styles:
        inline_code = styles["PRD Inline Code"]
    else:
        inline_code = styles.add_style("PRD Inline Code", WD_STYLE_TYPE.CHARACTER)
    _set_style_font(inline_code, MONO_FONT_NAME, BODY_SIZE)


def _add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_paragraph_spacing(paragraph, before=0, after=0, line=1.0)
    run = paragraph.add_run()
    _set_run_font(run, size=9)
    fld_char_begin = OxmlElement("w:fldChar")
    fld_char_begin.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = " PAGE "
    fld_char_separate = OxmlElement("w:fldChar")
    fld_char_separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    fld_char_end = OxmlElement("w:fldChar")
    fld_char_end.set(qn("w:fldCharType"), "end")
    run._r.extend((fld_char_begin, instr_text, fld_char_separate, text, fld_char_end))


def _configure_document(doc: Document) -> None:
    section = doc.sections[0]
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Inches(PAGE_WIDTH)
    section.page_height = Inches(PAGE_HEIGHT)
    section.top_margin = Inches(MARGIN)
    section.bottom_margin = Inches(MARGIN)
    section.left_margin = Inches(MARGIN)
    section.right_margin = Inches(MARGIN)
    _configure_styles(doc)
    footer = section.footer
    _add_page_number(footer.paragraphs[0])


def _shade(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)


def _set_cell_borders(cell, color: str = TABLE_BORDER, size: str = "6") -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "start", "bottom", "end", "insideH", "insideV"):
        tag = f"w:{edge}"
        border = borders.find(qn(tag))
        if border is None:
            border = OxmlElement(tag)
            borders.append(border)
        border.set(qn("w:val"), "single")
        border.set(qn("w:sz"), size)
        border.set(qn("w:space"), "0")
        border.set(qn("w:color"), color)


def _set_cell_padding(cell, top: int = 90, start: int = 120, bottom: int = 90, end: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    margins = tc_pr.first_child_found_in("w:tcMar")
    if margins is None:
        margins = OxmlElement("w:tcMar")
        tc_pr.append(margins)
    for key, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = margins.find(qn(f"w:{key}"))
        if node is None:
            node = OxmlElement(f"w:{key}")
            margins.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def _mark_header_row(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    header = tr_pr.find(qn("w:tblHeader"))
    if header is None:
        header = OxmlElement("w:tblHeader")
        tr_pr.append(header)
    header.set(qn("w:val"), "true")


def _set_fixed_table_layout(table) -> None:
    tbl_pr = table._tbl.tblPr
    layout = tbl_pr.find(qn("w:tblLayout"))
    if layout is None:
        layout = OxmlElement("w:tblLayout")
        tbl_pr.append(layout)
    layout.set(qn("w:type"), "fixed")


def _display_width(value: str) -> int:
    width = 0
    for char in value:
        width += 2 if unicodedata.east_asian_width(char) in "WF" else 1
    return max(1, width)


def _table_column_widths(rows: Sequence[Sequence[str]], usable_width: float) -> list[float]:
    count = max(len(row) for row in rows)
    weights = []
    for index in range(count):
        values = [row[index] if index < len(row) else "" for row in rows]
        weights.append(min(40, max(8, max(_display_width(v) for v in values))))
    total = sum(weights) or count
    widths = [usable_width * weight / total for weight in weights]
    min_width = 0.55
    for index, width in enumerate(widths):
        widths[index] = max(min_width, width)
    scale = usable_width / sum(widths)
    return [width * scale for width in widths]


def _split_table_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for char in text:
        if char == "|" and not escaped:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        escaped = char == "\\" and not escaped
        if char != "\\":
            escaped = False
    cells.append("".join(current).strip())
    return [cell.replace("\\|", "|") for cell in cells]


def _is_table_start(lines: Sequence[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and "|" in lines[index]
        and TABLE_SEPARATOR_RE.match(lines[index + 1]) is not None
    )


def _add_plain_text(paragraph, text: str, style: str | None = None, bold: bool | None = None) -> None:
    paragraph_style_name = paragraph.style.name if paragraph.style is not None else ""
    inherits_heading_size = paragraph_style_name == "Title" or paragraph_style_name.startswith("Heading ")
    parts = text.split("\n")
    for index, part in enumerate(parts):
        if part:
            run = paragraph.add_run(part)
            if style:
                run.style = style
            font_name = MONO_FONT_NAME if style == "PRD Inline Code" else FONT_NAME
            _set_run_font(run, font_name, size=None if inherits_heading_size and style is None else BODY_SIZE)
            if bold is not None:
                run.bold = bold
        if index < len(parts) - 1:
            paragraph.add_run().add_break(WD_BREAK.LINE)


def _add_hyperlink(paragraph, label: str, url: str) -> None:
    relation_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relation_id)
    run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    _set_rfonts(r_pr, FONT_NAME)
    color = OxmlElement("w:color")
    color.set(qn("w:val"), BLACK)
    r_pr.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    r_pr.append(underline)
    paragraph_style_name = paragraph.style.name if paragraph.style is not None else ""
    if paragraph_style_name != "Title" and not paragraph_style_name.startswith("Heading "):
        size = OxmlElement("w:sz")
        size.set(qn("w:val"), str(BODY_SIZE * 2))
        r_pr.append(size)
    run.append(r_pr)
    text = OxmlElement("w:t")
    text.text = label
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


def _add_inline(paragraph, text: str) -> None:
    cursor = 0
    for match in INLINE_RE.finditer(text):
        if match.start() > cursor:
            _add_plain_text(paragraph, text[cursor : match.start()])
        if match.group(1) is not None or match.group(2) is not None:
            _add_plain_text(paragraph, match.group(1) or match.group(2), bold=True)
        elif match.group(3) is not None:
            _add_plain_text(paragraph, match.group(3), style="PRD Inline Code")
        else:
            _add_hyperlink(paragraph, match.group(4), match.group(5))
        cursor = match.end()
    if cursor < len(text):
        _add_plain_text(paragraph, text[cursor:])


def _new_paragraph(doc: Document, text: str, style: str = "Normal", after: float = 6):
    paragraph = doc.add_paragraph(style=style)
    _set_paragraph_spacing(paragraph, after=after)
    _add_inline(paragraph, text)
    return paragraph


def _add_list_item(doc: Document, text: str, ordered: bool, level: int) -> None:
    style = "List Number" if ordered else "List Bullet"
    paragraph = doc.add_paragraph(style=style)
    _set_paragraph_spacing(paragraph, after=2, line=1.1)
    paragraph.paragraph_format.left_indent = Inches(0.25 * level)
    paragraph.paragraph_format.first_line_indent = Inches(-0.18)
    _add_inline(paragraph, text)


def _add_table(doc: Document, rows: Sequence[Sequence[str]]) -> None:
    if not rows:
        return
    column_count = max(len(row) for row in rows)
    normalized = [list(row) + [""] * (column_count - len(row)) for row in rows]
    table = doc.add_table(rows=len(normalized), cols=column_count)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_fixed_table_layout(table)
    widths = _table_column_widths(normalized, PAGE_WIDTH - 2 * MARGIN)
    for column, width in zip(table.columns, widths):
        column.width = Inches(width)
    compact_first_column = normalized[0][0].strip().lower() in {"id", "编号", "序号", "#"}
    for row_index, row_data in enumerate(normalized):
        row = table.rows[row_index]
        no_split = OxmlElement("w:cantSplit")
        row._tr.get_or_add_trPr().append(no_split)
        if row_index == 0:
            _mark_header_row(row)
        for col_index, value in enumerate(row_data):
            cell = row.cells[col_index]
            cell.width = Inches(widths[col_index])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _set_cell_borders(cell)
            _set_cell_padding(cell)
            _shade(cell, TABLE_HEADER if row_index == 0 else (TABLE_ALT if row_index % 2 == 0 else TABLE_WHITE))
            cell.text = ""
            paragraph = cell.paragraphs[0]
            _set_paragraph_spacing(paragraph, after=0, line=1.05)
            if compact_first_column and col_index == 0:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            else:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
            _add_inline(paragraph, value)
            for run in paragraph.runs:
                run.font.color.rgb = RGBColor.from_string("FFFFFF" if row_index == 0 else BLACK)
                if row_index == 0:
                    run.bold = True
    spacer = doc.add_paragraph()
    _set_paragraph_spacing(spacer, after=3, line=1.0)


def _consume_table(lines: Sequence[str], index: int) -> tuple[int, list[list[str]]]:
    rows = [_split_table_row(lines[index])]
    index += 2  # header separator is formatting, not a data row
    while index < len(lines) and lines[index].strip() and "|" in lines[index]:
        rows.append(_split_table_row(lines[index]))
        index += 1
    return index, rows


def _is_fence(line: str) -> bool:
    return bool(re.match(r"^\s*(```+|~~~+)", line))


def build_document(source: str) -> Document:
    doc = Document()
    _configure_document(doc)
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        heading = HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            text = heading.group(2).strip()
            if level == 1 and not doc.paragraphs:
                style = "Title"
            else:
                style = {1: "Heading 1", 2: "Heading 1", 3: "Heading 2"}[level]
            paragraph = _new_paragraph(doc, text, style=style, after={"Title": 14, "Heading 1": 7, "Heading 2": 5, "Heading 3": 4}[style])
            paragraph.paragraph_format.keep_with_next = True
            index += 1
            continue
        if _is_table_start(lines, index):
            index, rows = _consume_table(lines, index)
            _add_table(doc, rows)
            continue
        unordered = UL_RE.match(line)
        ordered = OL_RE.match(line)
        if unordered or ordered:
            match = unordered or ordered
            indent = len(match.group("indent").replace("\t", "    "))
            _add_list_item(doc, match.group("text"), ordered=ordered is not None, level=min(4, indent // 2))
            index += 1
            continue
        if _is_fence(line):
            fence = re.match(r"^\s*(```+|~~~+)", line).group(1)
            index += 1
            code_lines = []
            while index < len(lines) and not lines[index].lstrip().startswith(fence[0] * len(fence)):
                code_lines.append(lines[index])
                index += 1
            if index < len(lines):
                index += 1
            paragraph = doc.add_paragraph(style="Normal")
            _set_paragraph_spacing(paragraph, after=6, line=1.05)
            _add_plain_text(paragraph, "\n".join(code_lines), style="PRD Inline Code")
            continue
        paragraph_lines = [line]
        index += 1
        while index < len(lines) and lines[index].strip():
            next_line = lines[index]
            if HEADING_RE.match(next_line) or _is_table_start(lines, index) or UL_RE.match(next_line) or OL_RE.match(next_line) or _is_fence(next_line):
                break
            paragraph_lines.append(next_line)
            index += 1
        _new_paragraph(doc, "\n".join(paragraph_lines))
    return doc


def build_docx(input_path: Path, output_path: Path) -> None:
    source = input_path.read_text(encoding="utf-8")
    document = build_document(source)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(output_path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a Letter portrait PRD DOCX from Markdown.")
    parser.add_argument("input_markdown", nargs="?")
    parser.add_argument("output_docx", nargs="?")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    if not args.input_markdown or not args.output_docx:
        parser.print_usage(sys.stderr)
        return 2
    input_path = Path(args.input_markdown)
    output_path = Path(args.output_docx)
    if not input_path.is_file():
        print(f"Input Markdown does not exist: {input_path}", file=sys.stderr)
        return 2
    try:
        build_docx(input_path, output_path)
    except Exception as exc:  # CLI-friendly error while preserving a useful traceback for callers.
        print(f"Failed to build DOCX: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
