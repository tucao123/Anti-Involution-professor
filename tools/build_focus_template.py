#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「重点聚焦」蓝色单页 DOCX 模板（对照 resume.paicoding.com/showcases/featured-423）。

排版：连续单栏、紧凑、蓝色左侧竖条 + 浅蓝下边界的章节标题；
页眉左侧姓名 / 目标岗位 / 联系方式，右侧留空照片框由用户自行插入图片。
所有可润色字段都写成 {{slot}}，占位符白名单与 resume_templates.SLOTS 一致。

默认只写到 data/resume_template_import/docx/；加 --import 同时写入模板库。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import docx_template  # noqa: E402
from docx import Document  # noqa: E402
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.oxml import OxmlElement  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Cm, Pt, RGBColor  # noqa: E402

BLUE = RGBColor(0x1E, 0x3A, 0x8A)     # 标题深蓝
GRAY = RGBColor(0x47, 0x55, 0x69)     # 正文灰
BODY = RGBColor(0x0F, 0x17, 0x2A)
LIGHT = "DBEAFE"                       # 章节下边界浅蓝
BAR = "1E3A8A"                         # 章节左竖条深蓝
FONT = "微软雅黑"

TEMPLATE_ID = "focus_blue_01"
TEMPLATE_NAME = "重点聚焦 · 蓝色单页"
CATEGORY = "重点聚焦"


def _font(run, size: float, *, bold: bool = False, color: RGBColor = BODY) -> None:
    run.font.name = FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    run._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)


def _borders(paragraph, *, left: str | None = None, bottom: str | None = None) -> None:
    """给段落加左侧竖条 / 下边界，模拟 focus 模板的 bar 式章节标题。"""
    ppr = paragraph._p.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is None:
        pbdr = OxmlElement("w:pBdr")
        ppr.append(pbdr)
    for edge, color in (("left", left), ("bottom", bottom)):
        if not color:
            continue
        element = OxmlElement("w:" + edge)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), "18" if edge == "left" else "6")
        element.set(qn("w:space"), "6" if edge == "left" else "3")
        element.set(qn("w:color"), color)
        pbdr.append(element)


def _cell_border(cell, color: str = "CBD5E1", size: str = "6") -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        item = OxmlElement("w:" + edge)
        item.set(qn("w:val"), "single")
        item.set(qn("w:sz"), size)
        item.set(qn("w:color"), color)
        borders.append(item)
    tcpr.append(borders)


def _section(doc, title: str, slot: str) -> None:
    heading = doc.add_paragraph()
    heading.paragraph_format.space_before = Pt(7)
    heading.paragraph_format.space_after = Pt(2)
    _font(heading.add_run(title), 11, bold=True, color=BLUE)
    _borders(heading, left=BAR, bottom=LIGHT)
    body = doc.add_paragraph()
    body.paragraph_format.space_after = Pt(1)
    body.paragraph_format.line_spacing = 1.2
    _font(body.add_run("{{" + slot + "}}"), 10, color=BODY)


def build() -> bytes:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.8)
    section.left_margin = Cm(2.0)
    section.right_margin = Cm(2.0)

    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(10)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    normal.paragraph_format.space_after = Pt(0)

    header = doc.add_table(rows=1, cols=2)
    header.alignment = WD_TABLE_ALIGNMENT.CENTER
    header.autofit = False
    info, photo = header.rows[0].cells
    info.width = Cm(13.5)
    photo.width = Cm(3.2)
    photo.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    _cell_border(photo)
    photo.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER

    name_p = info.paragraphs[0]
    name_p.paragraph_format.space_after = Pt(2)
    _font(name_p.add_run("{{name}}"), 20, bold=True, color=BLUE)
    role_p = info.add_paragraph()
    role_p.paragraph_format.space_after = Pt(2)
    _font(role_p.add_run("{{target_role}}"), 12, bold=True, color=GRAY)
    contact_p = info.add_paragraph()
    _font(contact_p.add_run("{{contact}}"), 9, color=GRAY)

    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    _section(doc, "个人简介", "summary")
    _section(doc, "教育背景", "education")
    _section(doc, "工作经历", "experiences")
    _section(doc, "项目经历", "projects")
    _section(doc, "专业技能", "skills")
    _section(doc, "证书与荣誉", "certificates")

    import io
    buffer = io.BytesIO()
    doc.save(buffer)
    raw = buffer.getvalue()
    slots = docx_template.scan(raw)
    expected = {"name", "target_role", "contact", "summary", "education",
                "experiences", "projects", "skills", "certificates"}
    missing = sorted(expected - set(slots))
    if missing:
        raise SystemExit("模板缺少占位符：" + ", ".join(missing))
    if docx_template.has_external_refs(raw):
        raise SystemExit("模板包含外链资源，拒绝生成")
    return raw


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "data" / "resume_template_import" / "docx"))
    parser.add_argument("--import", dest="do_import", action="store_true",
                        help="同时写入项目模板库 .templates/resume/")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "重点聚焦-蓝色单页.docx"
    raw = build()
    target.write_bytes(raw)

    if args.do_import:
        import resume_templates as store
        store.save_docx({
            "id": TEMPLATE_ID,
            "name": TEMPLATE_NAME,
            "description": "连续单页 · 紧凑蓝条排版 · 全部润色字段 · 右侧照片框请自行插入图片",
            "category": CATEGORY,
            "rank": 1,
            "score": 999,
            "enabled": True,
        }, raw)
        print(f"imported={TEMPLATE_ID} store={store.ROOT}")
    print(f"built={target} bytes={len(raw)}")


if __name__ == "__main__":
    main()
