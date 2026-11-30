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

import docx_template  # noqa: E402
import resume_templates  # noqa: E402

SOURCE = Path(r"C:\Users\tucado\Desktop\测试简历.docx")
NS_V = "{urn:schemas-microsoft-com:vml}"
R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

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
        if text == "个人信息":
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
        from lxml import etree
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
    # 自我评价标题的黑块锚定在段落上时，跨页会错位盖住标题；改成锚定文字行。
    for shape in doc.element.iter(NS_V + "shape"):
        if "WS_Shape_17" in shape.get("id", ""):
            shape.set("style", shape.get("style", "").replace(
                "mso-position-vertical-relative:paragraph;margin-top:10.58pt",
                "mso-position-vertical-relative:text;margin-top:0pt"))
            break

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
        "description": "由测试简历原件提取 · 去证件照 · 槽位继承原件正文格式 · 保留原版组件",
        "category": "经典单栏", "rank": 999, "score": 999, "enabled": True,
    }, clean)
    print("imported", meta["slots"])
    print("components", docx_template.component_counts(clean))


if __name__ == "__main__":
    main()
