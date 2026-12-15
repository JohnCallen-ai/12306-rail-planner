#!/usr/bin/env python3
"""把出行方案 JSON 渲染成党政机关公文格式的 .docx。

排版依据《党政机关公文格式》（GB/T 9704—2012）：
    A4 纸，上 37mm、下 35mm、左 28mm、右 26mm（版心 156mm×225mm）
    标题：2 号方正小标宋简体，居中，固定行距 33 磅
    正文：3 号仿宋，首行缩进 2 字符，固定行距 28 磅
    一级标题：3 号黑体
    表格：5 号（10.5pt）仿宋，表头黑体，表题置于表下居中，跨页重复表头
    页脚：— 页码 —

依赖：python-docx（pip install python-docx）

用法：
    python build_official_doc.py plan.json 输出.docx
"""

from __future__ import annotations

import json
import pathlib
import sys

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt

# 六列及以上的表格用这套列宽（厘米），合计 15.7cm，等于版心宽度
DEFAULT_WIDTHS = [1.1, 4.9, 1.5, 5.3, 1.4, 1.5]


def _font(run, name: str, size: float, bold: bool = False) -> None:
    run.font.name = name
    run.font.size = Pt(size)
    run.font.bold = bold
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:eastAsia", "w:ascii", "w:hAnsi"):
        rfonts.set(qn(attr), name)


def _para(doc, text: str, name: str, size: float, indent=True, line=28,
          before=0, after=0, align=WD_ALIGN_PARAGRAPH.JUSTIFY):
    p = doc.add_paragraph()
    p.alignment = align
    pf = p.paragraph_format
    if indent:
        pf.first_line_indent = Pt(size * 2)
    pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    pf.line_spacing = Pt(line)
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    _font(p.add_run(text), name, size)
    return p


def _fill_cell(cell, text: str, align, size: float, name: str) -> None:
    cell.text = ""
    first = cell.paragraphs[0]
    for i, line in enumerate(str(text).split("\n")):
        p = first if i == 0 else cell.add_paragraph()
        p.alignment = align
        pf = p.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.line_spacing = 1.0
        _font(p.add_run(line), name, size)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER


def _add_table(doc, spec: dict) -> None:
    header = spec["header"]
    rows = spec["rows"]
    ncol = len(header)
    widths = [Cm(w) for w in spec.get("widths") or DEFAULT_WIDTHS[:ncol]]

    table = doc.add_table(rows=1, cols=ncol)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    table._tbl.tblPr.append(layout)

    head_row = table.rows[0]
    trpr = head_row._tr.get_or_add_trPr()
    trpr.append(OxmlElement("w:tblHeader"))
    trpr.append(OxmlElement("w:cantSplit"))
    for i, text in enumerate(header):
        cell = head_row.cells[i]
        cell.width = widths[i]
        _fill_cell(cell, text, WD_ALIGN_PARAGRAPH.CENTER, 10.5, "黑体")

    center_cols = set(spec.get("center_cols") or [0, len(header) - 2, len(header) - 1])
    for row in rows:
        tr = table.add_row()
        tr._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for i, val in enumerate(row):
            cell = tr.cells[i]
            cell.width = widths[i]
            align = WD_ALIGN_PARAGRAPH.CENTER if i in center_cols else WD_ALIGN_PARAGRAPH.LEFT
            _fill_cell(cell, val, align, 10.5, "仿宋")

    if spec.get("caption"):
        _para(doc, spec["caption"], "黑体", 10.5, indent=False, line=20,
              before=3, after=6, align=WD_ALIGN_PARAGRAPH.CENTER)


def _add_page_number(section) -> None:
    p = section.footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _font(p.add_run("— "), "宋体", 14)
    run = p.add_run()
    _font(run, "宋体", 14)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)
    _font(p.add_run(" —"), "宋体", 14)


def build(plan: dict, out_path: pathlib.Path) -> pathlib.Path:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.top_margin, sec.bottom_margin = Mm(37), Mm(35)
    sec.left_margin, sec.right_margin = Mm(28), Mm(26)

    normal = doc.styles["Normal"]
    normal.font.name = "仿宋"
    normal.font.size = Pt(16)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "仿宋")

    _para(doc, plan["title"], "方正小标宋简体", 22, indent=False, line=33,
          after=14, align=WD_ALIGN_PARAGRAPH.CENTER)

    for text in plan.get("intro") or []:
        _para(doc, text, "仿宋", 16)

    for section in plan.get("sections") or []:
        _para(doc, section["heading"], "黑体", 16)
        for text in section.get("paragraphs") or []:
            _para(doc, text, "仿宋", 16)
        if section.get("table"):
            _add_table(doc, section["table"])

    for text in plan.get("notes") or []:
        _para(doc, text, "仿宋", 16)

    _add_page_number(sec)

    out_path = pathlib.Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("用法：python build_official_doc.py plan.json 输出.docx")
    plan = json.loads(pathlib.Path(sys.argv[1]).read_text("utf-8"))
    out = build(plan, pathlib.Path(sys.argv[2]))
    print(f"已生成：{out}")


if __name__ == "__main__":
    main()
