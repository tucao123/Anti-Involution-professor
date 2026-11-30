#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从零生成干净 A4 默认 DOCX 模板（排版方案 R-1）。

只按《简历模板排版改进方案》第 1 节的版式意图重建空骨架：
顶部身份信息（普通段落 + 制表位，非表格）→ 教育 → 荣誉 → 项目 → 工作经历 → 技能 → 简介；
右上角用浮动 VML 文本框放空毕业照框（3.5×4.9cm），不写图片、不写个人信息。
不挖空任何真实简历、不继承畸形页高 / 空段落 / 表格结构；换简历版式恒定。
字段靠 {{slot}} 自身定位，空章节隐藏沿用 docx_template.hide_empty_sections。
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import docx_template  # noqa: E402
from docx import Document  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Cm, Pt, RGBColor  # noqa: E402

OUT = ROOT / "data" / "default_template" / "default.docx"
TEMPLATE_ID = "default"

# 章节顺序：标题段 + 紧邻的占位符内容段（空章节隐藏依赖这个相邻关系）。
SECTIONS = (
    ("教育背景", "education"),
    ("荣誉奖项", "certificates"),
    ("项目经历", "projects"),
    ("工作经历", "experiences"),
    ("专业技能", "skills"),
    ("个人简介", "summary"),
)
# 顶部身份信息：普通段落 + 制表位，不用 Word 表格；右侧留出毕业照框宽度。
IDENTITY_LINES = (("姓名", "name"), ("求职意向", "target_role"), ("联系方式", "contact"))
IDENTITY_TAB_CM = 2.6
IDENTITY_RIGHT_INDENT_CM = 4.2
PHOTO_FRAME_ID = "zhiyin_graduation_photo_frame"
PHOTO_W_CM = 3.5
PHOTO_H_CM = 4.9
VML_NS = "urn:schemas-microsoft-com:vml"
OFFICE_NS = "urn:schemas-microsoft-com:office:office"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
INK = RGBColor(0x1F, 0x4E, 0x79)
BODY_FONT = "微软雅黑"

HEADING_BEFORE_PT = 12
HEADING_AFTER_PT = 6
BODY_AFTER_PT = 7
BODY_LINE_SPACING = 1.35


def _font(run, size: float, bold: bool = False, color: RGBColor | None = None) -> None:
    run.font.name = BODY_FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.rFonts
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), BODY_FONT)


def _add_photo_frame(paragraph) -> None:
    """在段落内挂一个浮动 VML 文本框作为毕业照位置，不产生 Word 表格。

    python-docx 不直接支持文本框，这里只写最小 VML：固定 3.5×4.9cm、右上定位、
    浅灰「毕业照」提示；无图片、无个人信息、无占位符，不参与字段替换与隐藏。
    """
    run = paragraph.add_run("\u200b")  # 零宽空格：段落非空但不占可见宽度
    pict = etree.SubElement(run._r, "{%s}pict" % WORD_NS)
    nsmap = {"v": VML_NS, "o": OFFICE_NS, "w": WORD_NS}
    shapetype = etree.SubElement(pict, "{%s}shapetype" % VML_NS, nsmap=nsmap)
    shapetype.set("id", "_x0000_t202")
    shapetype.set("coordsize", "21600,21600")
    shapetype.set("{%s}spt" % OFFICE_NS, "202")
    shapetype.set("path", "m,l,21600r21600,l21600,xe")
    etree.SubElement(shapetype, "{%s}stroke" % VML_NS, joinstyle="miter")
    etree.SubElement(shapetype, "{%s}path" % VML_NS,
                     gradientshapeok="t", **{"{%s}connecttype" % OFFICE_NS: "rect"})

    shape = etree.SubElement(pict, "{%s}shape" % VML_NS, nsmap=nsmap)
    shape.set("id", PHOTO_FRAME_ID)
    shape.set("type", "#_x0000_t202")
    shape.set("style", (
        "position:absolute;margin-left:15cm;margin-top:2.2cm;"
        "width:%scm;height:%scm;z-index:1;"
        "mso-position-horizontal-relative:page;mso-position-vertical-relative:page"
    ) % (PHOTO_W_CM, PHOTO_H_CM))
    shape.set("fillcolor", "#F2F2F2")
    shape.set("stroked", "t")
    shape.set("strokecolor", "#808080")
    shape.set("strokeweight", "1pt")
    textbox = etree.SubElement(shape, "{%s}textbox" % VML_NS, inset="0,0,0,0")
    content = etree.SubElement(textbox, "{%s}txbxContent" % WORD_NS)
    para = etree.SubElement(content, "{%s}p" % WORD_NS)
    props = etree.SubElement(para, "{%s}pPr" % WORD_NS)
    alignment = etree.SubElement(props, "{%s}jc" % WORD_NS)
    alignment.set("{%s}val" % WORD_NS, "center")
    text_run = etree.SubElement(para, "{%s}r" % WORD_NS)
    run_props = etree.SubElement(text_run, "{%s}rPr" % WORD_NS)
    etree.SubElement(run_props, "{%s}color" % WORD_NS).set("{%s}val" % WORD_NS, "BFBFBF")
    etree.SubElement(run_props, "{%s}sz" % WORD_NS).set("{%s}val" % WORD_NS, "16")
    etree.SubElement(text_run, "{%s}t" % WORD_NS).text = "毕业照"


def build() -> bytes:
    doc = Document()
    # Document() 默认带一个空段落；先清空 body，保证零空段落。
    body = doc.element.body
    for child in list(body):
        if child.tag.endswith("}p") or child.tag.endswith("}tbl"):
            body.remove(child)
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.2)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(2.5)

    # 毕业照框：独立锚点段落，避免表格，也不受身份字段空值隐藏影响。
    anchor = doc.add_paragraph()
    anchor.paragraph_format.space_after = Pt(0)
    anchor.paragraph_format.line_spacing = Pt(1)
    _add_photo_frame(anchor)

    # 顶部身份信息：三行普通段落 + 制表位；右侧留出毕业照框，不与文字重叠。
    for label, slot in IDENTITY_LINES:
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.space_after = Pt(4)
        paragraph.paragraph_format.right_indent = Cm(IDENTITY_RIGHT_INDENT_CM)
        paragraph.paragraph_format.tab_stops.add_tab_stop(
            Cm(IDENTITY_TAB_CM), WD_TAB_ALIGNMENT.LEFT)
        _font(paragraph.add_run(label + "：\t"), 9.5, bold=True, color=INK)
        _font(paragraph.add_run("{{" + slot + "}}"), 9.5)

    for title, slot in SECTIONS:
        heading = doc.add_paragraph()
        heading.paragraph_format.space_before = Pt(HEADING_BEFORE_PT)
        heading.paragraph_format.space_after = Pt(HEADING_AFTER_PT)
        _font(heading.add_run(title), 11, bold=True, color=INK)
        body = doc.add_paragraph()
        body.paragraph_format.space_after = Pt(BODY_AFTER_PT)
        body.paragraph_format.line_spacing = BODY_LINE_SPACING
        _font(body.add_run("{{" + slot + "}}"), 9.5)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def inspect(raw: bytes) -> dict:
    doc = Document(io.BytesIO(raw))
    section = doc.sections[0]
    # 只统计正文空段落（Word 默认页眉 / 页脚各带一个空段，不撑高度、不计入）。
    empty = sum(1 for p in docx_template._iter_paragraphs(doc) if not p.text.strip())
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        xml = archive.read("word/document.xml")
    return {
        "page_width_cm": round(section.page_width.cm, 2),
        "page_height_cm": round(section.page_height.cm, 2),
        "margins_cm": [round(x.cm, 2) for x in
                       (section.top_margin, section.bottom_margin,
                        section.left_margin, section.right_margin)],
        "empty_paragraphs": empty,
        "total_tables": xml.count(b"<w:tbl>"),
        "photo_frame": (PHOTO_FRAME_ID.encode() in xml and "毕业照".encode() in xml),
        "slots": docx_template.scan(raw),
        "residual": residual(raw),
    }


def residual(raw: bytes) -> list[str]:
    """兜底校验：剔除 {{slot}} 后不得残留任何数字 / 英文 / 实体词。"""
    import re
    from build_default_template import residual as legacy_residual
    return legacy_residual(raw)


def main() -> None:
    raw = build()
    report = inspect(raw)
    expected = ["name", "target_role", "contact", "education", "certificates",
                "projects", "experiences", "skills", "summary"]
    ok = (report["page_width_cm"] == 21.0 and report["page_height_cm"] == 29.7
          and report["empty_paragraphs"] == 0
          and report["total_tables"] == 0
          and report["photo_frame"] is True
          and all(slot in report["slots"] for slot in expected)
          and not report["residual"])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(raw)
    (OUT.parent / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    if not ok:
        raise SystemExit("干净 A4 模板自检失败，不得入库")

    if "--import" in sys.argv:
        import resume_templates as store
        meta = store.save_docx({
            "id": TEMPLATE_ID, "name": "标准 A4 · 单页",
            "description": "代码生成的干净 A4 骨架：非表格身份信息 + 右上毕业照框 + 六个分块，空章节自动隐藏",
            "category": "默认", "rank": 0, "score": 0, "enabled": True,
        }, raw)
        print("imported:", meta["id"], "slots:", meta["slots"], "store:", store.ROOT)


if __name__ == "__main__":
    main()
