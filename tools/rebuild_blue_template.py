#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从完好原件重建 blue_photo_free 模板：只换样例事实为槽位，不改字体版式。

关键点：占位符必须写进原件里真正承载正文的 run，而不是段落里的空 run，
否则填充后的中文会继承 Times New Roman 12pt，出现字体混排。
"""
from __future__ import annotations

import copy
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Cm, Pt  # noqa: E402
from lxml import etree  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import docx_template  # noqa: E402
import resume_templates  # noqa: E402

SOURCE = Path(r"C:\Users\tucado\Desktop\测试简历.docx")
NS_V = "{urn:schemas-microsoft-com:vml}"
NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

# 章节标题：中文 → 原版英文。标题黑块原本是浮动 VML，跨页后会与文字脱节；
# 改成随文字流动的单行表格：左单元格黑底白字，右单元格原版英文，行高继承原件。
SECTION_TITLES = {
    "个人信息": "Personal information",
    "教育背景": "Educational background",
    "项目经历": "Project experience",
    "校园经历": "Campus experience",
    "荣誉证书": "Certificate",
    "自我评价": "Self-evaluation",
}
TITLE_LEFT_TWIPS = 1894       # 94.71pt，与原版黑块同宽
TITLE_ROW_TWIPS = 10656       # 页面正文宽 11486 - 左缩进 830
TITLE_LEFT_INDENT = 830
TITLE_ROW_HEIGHT = 564        # 28.2pt，与原版黑块同高

# 段落号对应完好原件；每段：目标槽位 + 正文字号 + 左缩进(cm) + 对齐。
# 所有正文槽位统一左缩进 / 右缩进 / 左对齐，避免项目经历比其它章节整体右移。
BODY_INDENT = 1.40
BODY_RIGHT = 1.13
BODY = {
    7:  ("{{education}}", 11, BODY_INDENT, "left"),
    11: ("{{projects}}", 11, BODY_INDENT, "left"),
    17: ("{{experiences}}", 11, BODY_INDENT, "left"),   # 原件为右对齐，统一为左对齐
    22: ("{{certificates}}", 11, BODY_INDENT, "left"),
    24: ("{{summary}}", 11, BODY_INDENT, "left"),
}
# 15 / 19 是原件里包裹校园经历的连续分节符（其中 19 是双栏），必须一起删掉，
# 否则列表展开后多余项会被 Word 塞进右侧栏，看起来像跑到标题右边。
DELETE = (8, 9, 12, 13, 14, 15, 18, 19, 20)
TEXTBOX = (
    ("姓名：", "{{name}}"),
    ("手机号码：", "{{contact}}"),
    ("邮箱：", "{{email}}"),
    ("毕业院校：", "{{school}}"),
    ("年龄：", "{{age}}"),
    ("政治面貌：", "{{politics}}"),
)
# 个人信息标题的中英文都要保留：英文副标题与其他章节一样是原版样式，
# 之前重建时被当成无关文本框清空，导致「个人信息」和下方章节长得不一样。
KEEP_TEXTS = ("个人信息", "Personal information")


def clear_run(run) -> None:
    docx_template.set_run_text(run, "")


def set_run_font(run, size: int, *, bold: bool = False) -> None:
    run.font.name = "SimHei"
    run.font.size = Pt(size)
    run.font.bold = bold
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    for key in ("w:eastAsia", "w:ascii", "w:hAnsi"):
        rfonts.set(qn(key), "SimHei")


def put_slot(paragraph, token: str, size: int, align: str, indent: float) -> None:
    """把槽位放到第一段真正有正文的 run 上，其余 run 只清文本、不动组件。"""
    runs = list(paragraph.runs)
    carrier = next((r for r in runs if r.text.strip()), None)
    if carrier is None:
        carrier = paragraph.add_run(token)
    else:
        docx_template.set_run_text(carrier, token)
    for run in runs:
        if run is not carrier:
            clear_run(run)
    set_run_font(carrier, size)
    paragraph.paragraph_format.left_indent = Cm(indent)
    paragraph.paragraph_format.right_indent = Cm(BODY_RIGHT)
    paragraph.paragraph_format.first_line_indent = Cm(0)
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    paragraph.paragraph_format.alignment = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }[align]


def _w(tag: str, **attrs: str):
    element = etree.Element(NS_W + tag)
    for key, value in attrs.items():
        element.set(NS_W + key, str(value))
    return element


def flatten_personal_header(doc) -> None:
    """把背景图里“个人信息”的浮动黑块改成与其他标题一致的通栏横线。

    原图的黑块比随文表格窄 5pt、左移 5pt，横线又从黑块右边缘才开始；
    清掉黑块并把横线补到最左侧，表格标题盖上去后六个标题外观完全相同。
    """
    def dark(pixel) -> bool:
        return pixel[3] > 200 and max(pixel[:3]) < 80

    for rel_id, rel in list(doc.part.rels.items()):
        if "Merge13Paths" not in str(getattr(rel, "target_ref", "") or ""):
            continue
        part = rel.target_part
        image = Image.open(io.BytesIO(part.blob)).convert("RGBA")
        width = 0
        while width < image.width and dark(image.getpixel((width, 0))):
            width += 1
        height = 0
        while height < image.height and dark(image.getpixel((0, height))):
            height += 1
        assert 300 < width < 500 and 80 < height < 160, (width, height)
        line_height = 0
        probe_x = min(width + 10, image.width - 1)
        probe_y = height - 1
        while probe_y >= 0 and dark(image.getpixel((probe_x, probe_y))):
            line_height += 1
            probe_y -= 1
        assert 3 <= line_height <= 10, line_height
        for y in range(height):
            for x in range(width):
                image.putpixel((x, y), (0, 0, 0, 0))
        # 原横线在黑块内部，和下方章节「横线在黑块下方约 3.4pt」不一致；
        # 背景图按 300dpi 绘制，整体下移 27px（约 6.5pt）后与随文表格对齐。
        line_drop = 27
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, height - line_height - 1, image.width - 1, height - 1),
                       fill=(0, 0, 0, 0))
        draw.rectangle((0, height - line_height + line_drop,
                        image.width - 1, height - 1 + line_drop),
                       fill=(0, 0, 0, 255))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        part._blob = buffer.getvalue()
        return
    raise AssertionError("未找到个人信息背景图关系")


def tableize_section_titles(doc) -> int:
    """把五个浮动黑块标题换成表格标题，任何简历、任何分页都不会错位。

    保留原版 run（字体/字号/加粗/颜色）和段前间距，只改变承载容器：
    spacer 段落承接原来的段前距离，表格左格是黑块，右格是英文副标题。
    个人信息标题原本放在 VML 文本框里，这里也一并提到随文表格，
    让六个标题的黑块尺寸、缩进和英文位置完全一致。
    """
    converted = 0
    for paragraph in list(doc.element.iter(NS_W + "p")):
        runs = list(paragraph.iter(NS_W + "r"))
        texts = ["".join(t.text or "" for t in run.findall(NS_W + "t")).strip()
                 for run in runs]
        zh_index = next((i for i, text in enumerate(texts) if text in SECTION_TITLES), None)
        if zh_index is None:
            continue
        english = SECTION_TITLES[texts[zh_index]]
        if english not in texts:
            continue
        en_index = texts.index(english)

        parent = paragraph.getparent()
        position = parent.index(paragraph)
        spacing = paragraph.find(NS_W + "pPr/" + NS_W + "spacing")
        before = spacing.get(NS_W + "before", "0") if spacing is not None else "0"

        spacer = _w("p")
        spacer_pr = _w("pPr")
        spacer_pr.append(_w("spacing", before=before, after=0, line=1, lineRule="exact"))
        spacer.append(spacer_pr)
        spacer_run = _w("r")
        spacer_run.append(_w("rPr"))
        spacer_run.find(NS_W + "rPr").append(_w("sz", val=2))
        spacer.append(spacer_run)

        table = _w("tbl")
        table_pr = _w("tblPr")
        table_pr.append(_w("tblW", w=TITLE_ROW_TWIPS, type="dxa"))
        table_pr.append(_w("tblInd", w=TITLE_LEFT_INDENT, type="dxa"))
        table_pr.append(_w("tblLayout", type="fixed"))
        borders = _w("tblBorders")
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            borders.append(_w(side, val="nil"))
        table_pr.append(borders)
        margins = _w("tblCellMar")
        for side in ("top", "left", "bottom", "right"):
            margins.append(_w(side, w=0, type="dxa"))
        table_pr.append(margins)
        table.append(table_pr)
        grid = _w("tblGrid")
        grid.append(_w("gridCol", w=TITLE_LEFT_TWIPS))
        grid.append(_w("gridCol", w=TITLE_ROW_TWIPS - TITLE_LEFT_TWIPS))
        table.append(grid)

        row = _w("tr")
        row.append(_w("trPr"))
        for width, index, align, shaded in (
            (TITLE_LEFT_TWIPS, zh_index, "left", True),
            (TITLE_ROW_TWIPS - TITLE_LEFT_TWIPS, en_index, "right", False),
        ):
            cell = _w("tc")
            cell_pr = _w("tcPr")
            cell_pr.append(_w("tcW", w=width, type="dxa"))
            if shaded:
                cell_pr.append(_w("shd", val="clear", fill="1E1E1E"))
            cell_pr.append(_w("vAlign", val="center"))
            cell.append(cell_pr)
            cell_paragraph = _w("p")
            cell_ppr = _w("pPr")
            cell_ppr.append(_w("jc", val=align))
            cell_ppr.append(_w("spacing", before=0, after=0,
                               line=TITLE_ROW_HEIGHT, lineRule="exact"))
            cell_paragraph.append(cell_ppr)
            cell_paragraph.append(copy.deepcopy(runs[index]))
            cell.append(cell_paragraph)
            row.append(cell)
        table.append(row)

        parent.insert(position, spacer)
        parent.insert(position + 1, table)
        parent.remove(paragraph)
        converted += 1
    return converted


def main() -> None:
    doc = Document(io.BytesIO(SOURCE.read_bytes()))
    paras = list(doc.paragraphs)

    # 顶部：只把求职意向换成槽位，其余标题 run 与制表位原样保留。
    for run in paras[0].runs:
        if "ai应用开发工程师" in run.text:
            docx_template.set_run_text(run, run.text.replace("ai应用开发工程师", "{{target_role}}"))
    # 各章节英文副标题按原版保留。校园经历原版被双栏分节拆到单独段落，
    # 这里把英文合并回标题行，保持「中文标题\t英文」与其他章节一致。
    campus_title = paras[16]
    campus_en = next((r for r in paras[18].runs if "Campus experience" in r.text), None)
    if campus_en is not None:
        from docx.enum.text import WD_TAB_ALIGNMENT
        tab = campus_title.add_run("\t")
        tab.font.bold = True
        tab.font.size = Pt(15)
        campus_title._p.append(copy.deepcopy(campus_en._r))
        campus_title.paragraph_format.tab_stops.add_tab_stop(Cm(15.19), WD_TAB_ALIGNMENT.LEFT)

    for index, (token, size, indent, align) in BODY.items():
        put_slot(paras[index], token, size, align, indent)

    # 教育首行恢复原版：时间 / 学校 / 专业三列用原版制表位对齐，13pt 加粗；
    # 后续行由渲染引擎按正文 11pt 处理。原段落自带 tabs / 缩进，这里只设字号与加粗。
    edu_carrier = next((r for r in paras[7].runs if "{{education}}" in r.text), None)
    if edu_carrier is not None:
        set_run_font(edu_carrier, 13, bold=True)
        paras[7].paragraph_format.left_indent = Cm(1.192)
        paras[7].paragraph_format.right_indent = None

    for para in docx_template._textbox_paragraphs(doc):
        text = para.text.strip()
        if text in KEEP_TEXTS:
            continue
        for prefix, token in TEXTBOX:
            if text.startswith(prefix):
                runs = list(para.runs)
                carrier = next((r for r in runs if prefix in r.text), None)
                if carrier is None:
                    carrier = next((r for r in runs if r.text.strip()), None)
                if carrier is None:
                    carrier = para.add_run(prefix + token)
                else:
                    extra = "" if token.startswith(prefix) else token
                    docx_template.set_run_text(carrier, prefix + extra)
                for run in runs:
                    if run is not carrier:
                        clear_run(run)
                set_run_font(carrier, 11)
                break
        else:
            for run in para.runs:
                clear_run(run)

    for index in DELETE:
        element = paras[index]._element
        element.getparent().remove(element)

    # 双保险：模板里任何残留的多栏分节都收敛成单栏。
    docx_template._flatten_columns(doc)

    def drop_image(keyword: str, label: str) -> None:
        """删掉指定图片的形状与关系，不动其它组件。"""
        found = False
        for rel_id, rel in list(doc.part.rels.items()):
            if keyword not in str(getattr(rel, "target_ref", "") or ""):
                continue
            for image in list(doc.element.iter(NS_V + "imagedata")):
                if image.get(R_ID) == rel_id:
                    shape = image.getparent()
                    shape.getparent().remove(shape)
                    found = True
                    break
            del doc.part.rels[rel_id]
        assert found, "未找到%s图片关系" % label

    # 原证件照删掉后，在原位留一个灰色矩形占位框，提示用户自行放照片。
    photo_pict = None
    photo_style = ""
    for pict in doc.element.iter(qn("w:pict")):
        for shape in pict.iter(NS_V + "shape"):
            if "Depth2" in shape.get("alt", ""):
                photo_pict = pict
                photo_style = shape.get("style", "")
                break
        if photo_pict is not None:
            break
    drop_image("Depth2", "证件照")
    if photo_pict is not None:
        rect = etree.Element(NS_V + "rect")
        rect.set("style", photo_style)
        rect.set("alt", "照片占位框")
        rect.set("fillcolor", "#D9D9D9")
        rect.set("stroked", "t")
        rect.set("strokecolor", "#BFBFBF")
        rect.set("strokeweight", "0.75pt")
        photo_pict.append(rect)
    # 4×41pt 的竖排点状图会落在校园经历左侧，渲染成莫名其妙的黑点，去掉。
    drop_image("Merge3Paths", "竖排点状装饰")
    # 个人信息黑块来自背景图，先清掉并补通栏线，六个标题再用同一套随文表格。
    flatten_personal_header(doc)
    converted = tableize_section_titles(doc)
    assert converted == len(SECTION_TITLES), "标题表格化数量异常：%d" % converted

    buffer = io.BytesIO()
    doc.save(buffer)
    clean = buffer.getvalue()
    slots = docx_template.scan(clean)
    residual = resume_templates.residual_facts(clean)
    assert not residual, residual
    assert {"name", "contact", "email", "school", "age", "politics", "target_role",
            "education", "projects", "experiences", "certificates", "summary"} <= set(slots)
    meta = resume_templates.save_docx({
        "id": "blue_photo_free", "name": "蓝色单页 · 无照片版",
        "description": "由测试简历原件提取 · 去证件照 · 槽位继承原件正文格式 · 标题改为随文表格不跨页错位",
        "category": "经典单栏", "rank": 999, "score": 999, "enabled": True,
    }, clean)
    print("imported", meta["slots"])
    print("components", docx_template.component_counts(clean))


if __name__ == "__main__":
    main()
