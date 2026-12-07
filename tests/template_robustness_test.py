#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-4 换简历鲁棒性：3 份结构各异的简历导出后版式参数恒定，只有内容变化。

新模板由代码从零生成、不读任何源简历，因此"换简历出 bug"的前提被消除。
本测试模拟 3 份不同结构简历（表格数 2 / 4 / 8、章节标题写法不同）解析出的
字段组合，走真实 /api/resume-export，断言 A4 / 零空段落 / 章节顺序恒定。
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import docx_template  # noqa: E402
import server  # noqa: E402
from routers.resume_templates import _split_education  # noqa: E402

PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


# 3 份结构各异源简历解析后的字段组合（内容不同，章节归属一致）。
RESUMES = (
    {"name": "甲", "target_role": "后端工程师", "contact": "13800000001",
     "summary": "简介甲", "education": "本科 计算机",
     "projects": ["项目A1：做了X", "项目A2：做了Y"],
     "experiences": ["公司甲：任职描述"], "skills": "Python、SQL", "certificates": ["证书甲"]},
    {"name": "乙", "target_role": "AI工程师", "contact": "13800000002",
     "summary": "简介乙", "education": "硕士 人工智能",
     "projects": ["项目B1"], "experiences": [], "skills": "RAG、LangChain", "certificates": []},
    {"name": "丙", "target_role": "数据工程师", "contact": "13800000003",
     "summary": "简介丙", "education": "本科 统计学",
     "projects": ["项目C1：甲", "项目C2：乙", "项目C3：丙"],
     "experiences": ["公司乙：甲", "公司丙：乙"], "skills": "Spark、Flink",
     "certificates": ["证书乙", "证书丙"]},
)

CHAPTERS = ("教育背景", "荣誉奖项", "项目经历", "工作经历", "专业技能", "个人简介")


def main():
    client = TestClient(server.app)
    from auth_test_helper import register_session
    register_session(client, tag="rb")

    signatures = []
    for index, fields in enumerate(RESUMES, 1):
        payload = {"template_id": "default", **fields}
        resp = client.post("/api/resume-export", json=payload)
        ok("第%d份简历导出成功" % index, resp.status_code == 200,
           "%s %s" % (resp.status_code, resp.text[:120]))
        if resp.status_code != 200:
            continue
        doc = Document(io.BytesIO(resp.content))
        sec = doc.sections[0]
        # 版式签名：页面参数 + 全部章节标题顺序（含隐藏；隐藏只改字体显隐、不删段落）
        # 空章节隐藏是特性，不是版式漂移，因此签名包含所有骨架章节。
        all_texts = [p.text.strip() for p in doc.paragraphs]
        chapters = tuple(t for t in all_texts if t in CHAPTERS)
        visible = [p.text.strip() for p in doc.paragraphs
                   if p.text.strip() and not all(r.font.hidden for r in p.runs)]
        empty_body = sum(1 for p in docx_template._iter_paragraphs(doc)
                         if not p.text.strip() and
                         not all(r.font.hidden for r in p.runs))
        signatures.append((round(sec.page_width.cm, 2), round(sec.page_height.cm, 2),
                           round(sec.top_margin.cm, 2), round(sec.left_margin.cm, 2),
                           chapters, empty_body, len(doc.tables)))
        # 第 2 份证书 / 工作为空：对应章节标题与占位符必须隐藏。
        if index == 2:
            hidden_titles = {p.text.strip() for p in doc.paragraphs
                             if p.text.strip() in CHAPTERS and
                             all(r.font.hidden for r in p.runs)}
            ok("空章节（荣誉 / 工作）自动隐藏",
               {"荣誉奖项", "工作经历"} <= hidden_titles, str(hidden_titles))

    if len(signatures) == len(RESUMES):
        ok("3 份简历版式参数完全一致", len(set(signatures)) == 1, str(signatures))
        sig = signatures[0]
        ok("版式为 A4 且零可见空段落",
           sig[0] == 21.0 and sig[1] == 29.7 and sig[5] == 0, str(sig))
        ok("章节顺序恒定且为设计顺序", sig[4] == CHAPTERS, str(sig[4]))
        ok("身份信息非表格且零 Word 表格", sig[6] == 0, str(sig[6]))

    # 内容确实随简历变化（不是同一份固定输出）。
    r1 = client.post("/api/resume-export", json={"template_id": "default", **RESUMES[0]})
    r2 = client.post("/api/resume-export", json={"template_id": "default", **RESUMES[1]})
    if r1.status_code == 200 and r2.status_code == 200:
        t1 = "\n".join(p.text for p in Document(io.BytesIO(r1.content)).paragraphs)
        t2 = "\n".join(p.text for p in Document(io.BytesIO(r2.content)).paragraphs)
        ok("变的只有填入内容", "项目A1" in t1 and "项目B1" in t2 and "项目A1" not in t2,
           "内容未随简历变化")

    # 用户提供的示例简历已转成无照片模板：文本框槽位可扫描 / 回填，证件照已移除。
    def vml(data):
        with ZipFile(io.BytesIO(data)) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", "ignore")
        return (xml.count("<v:shape"), xml.count("<v:imagedata"),
                xml.count("Horizontal Line"), xml.count("Rectangle"))

    custom = ROOT / ".templates" / "resume" / "blue_photo_free.docx"
    if custom.is_file():
        raw = custom.read_bytes()
        slots = docx_template.scan(raw)
        ok("无照片模板含文本框槽位",
           {"name", "contact", "email", "school", "age", "politics", "target_role"} <= set(slots),
           str(slots))
        with ZipFile(custom) as archive:
            media = [name for name in archive.namelist() if name.startswith("word/media/")]
            doc_xml = archive.read("word/document.xml").decode("utf-8", "ignore")
        ok("模板已去掉证件照", not any("Depth2" in name for name in media), str(media))
        ok("模板已去掉校园经历左侧点状图", not any("Merge3Paths" in name for name in media), str(media))
        ok("照片位留灰色占位框",
           "<v:rect" in doc_xml and "#D9D9D9" in doc_xml,
           "missing gray placeholder")
        ok("模板保留分隔线 / 装饰图组件", vml(raw) == (13, 1, 6, 0), str(vml(raw)))
        import re as _re
        _title_tables = _re.findall(r'<w:tbl>.*?</w:tbl>', doc_xml, _re.S)
        ok("六个标题黑块改为随文表格（跨页不错位）",
           len(_title_tables) == 6 and
           all('w:fill="1E1E1E"' in table and 'w:val="FFFFFF"' in table
               for table in _title_tables) and
           'WS_Shape_17' not in doc_xml,
           "%d tables / shape17=%s" % (len(_title_tables), 'WS_Shape_17' in doc_xml))
        _textboxes = re.findall(r'<w:txbxContent>(.*?)</w:txbxContent>', doc_xml, re.S)
        ok("个人信息标题与其余标题同款（随文表格，不再来自浮动文本框）",
           doc_xml.count("个人信息") == 1 and
           doc_xml.count("Personal information") == 1 and
           not any("个人信息" in box for box in _textboxes) and
           '>个人信息<' in doc_xml and '>Personal information<' in doc_xml)
        # embedding.py 会把 .bge_env 插到 sys.path[0]；其中 PIL 的 _imaging 是 cp313
        # 专用二进制，用 3.12 跑测试时 ABI 不匹配。此处临时排除，走主环境完好的 Pillow。
        _bge_dir = str(ROOT / ".bge_env")
        _saved_path = list(sys.path)
        sys.path[:] = [p for p in sys.path if p != _bge_dir]
        for _k in [k for k in list(sys.modules) if k == "PIL" or k.startswith("PIL.")]:
            del sys.modules[_k]
        try:
            from PIL import Image as _Image
        finally:
            sys.path[:] = _saved_path
        with ZipFile(custom) as archive:
            header_png = next((archive.read(name) for name in archive.namelist()
                               if name.startswith("word/media/") and
                               name.endswith(".PNG")), None)
        _image = _Image.open(io.BytesIO(header_png)).convert("RGBA")
        line_rows = [y for y in range(160)
                     if sum(1 for x in range(500, 2000, 10)
                            if _image.getpixel((x, y))[3] > 200 and
                            max(_image.getpixel((x, y))[:3]) < 80) > 100]
        ok("个人信息横线已下移到黑块下方（与其它章节一致）",
           bool(line_rows) and 125 <= min(line_rows) <= 145,
           str((min(line_rows), max(line_rows)) if line_rows else None))
        split_project = docx_template._split_project(
            "员工答疑机器人 2026年 7月 - 2026年 8月 技术栈：Python + LlamaIndex")
        ok("项目起止时间不被当成项目名分隔符",
           split_project is not None and "2026年 7月 - 2026年 8月" in split_project[0]
           and split_project[1].startswith("技术栈"), str(split_project))
        timed_cases = (
            ("AI 神态复原平台 · 合规人像神态动画系统 2026年7月\n至今 技术栈：FastAPI",
             "AI 神态复原平台 · 合规人像神态动画系统", "2026年7月 - 至今", "技术栈：FastAPI"),
            ("问渠 — 1688 智能体\n独立开发 2026年10月 - 至今 技术栈：Python",
             "问渠 — 1688 智能体 独立开发", "2026年10月 - 至今", "技术栈：Python"),
        )
        ok("项目时间从标题/正文中抽出为独立字段",
           all(docx_template.split_project_parts(text) == (name, time, body)
               for text, name, time, body in timed_cases),
           str([docx_template.split_project_parts(x[0]) for x in timed_cases]))
        time_variants = (
            "项目A 2026年7月至今 技术栈：Python",
            "项目B 2026年7月至2026年8月 技术栈：Python",
            "项目C 2023.09~2027.06 技术栈：Python",
            "项目D 2026年7月—2026年8月 技术栈：Python",
        )
        ok("项目时间连接符统一为半角减号",
           all(docx_template.split_project_parts(text)[1].count(" - ") == 1
               for text in time_variants),
           str([docx_template.split_project_parts(x)[1] for x in time_variants]))
        role_cases = (
            ("项目A 负责人 2026年7月至今 技术栈：Python", "负责人"),
            ("项目B 核心成员 2023.09-2027.06 项目简介：做了什么", "核心成员"),
        )
        ok("角色词留在项目标题行，不塞进正文",
           all(docx_template.split_project_parts(text)[0].endswith(role) and
               role not in docx_template.split_project_parts(text)[2]
               for text, role in role_cases),
           str([docx_template.split_project_parts(x) for x, _ in role_cases]))
        stack_cases = (
            ("问答 2026年10月 - 至今 技术栈：Python, FastAPI, Pydantic, Uvicorn 项目简介：做了什么",
             "技术栈：Python、FastAPI、Pydantic、Uvicorn 项目简介：做了什么"),
            ("AI 2026年7月至今 技术栈：FastAPI + Python；SQLAlchemy（MIT，支持非人脸），Vue 3 项目简介：演示",
             "技术栈：FastAPI + Python、SQLAlchemy（MIT，支持非人脸）、Vue 3 项目简介：演示"),
        )
        ok("技术栈分隔符统一为中文顿号，括号内逗号保留",
           all(docx_template.split_project_parts(text)[2] == body
               for text, body in stack_cases),
           str([docx_template.split_project_parts(x)[2] for x, _ in stack_cases]))
        timed_export = docx_template.render(raw, {
            "target_role": "后端工程师", "projects": [timed_cases[0][0]]})
        timed_doc = Document(io.BytesIO(timed_export))
        title_para = next(p for p in timed_doc.paragraphs
                          if p.text.startswith("AI 神态复原平台"))
        body_para = next(p for p in timed_doc.paragraphs
                         if p.text.startswith("技术栈"))
        ok("项目时间在小标题行右对齐加粗，正文不再重复",
           "2026年7月 - 至今" in title_para.text and "\t" in title_para.text and
           all(r.bold for r in title_para.runs if r.text.strip()) and
           any(t.alignment == WD_TAB_ALIGNMENT.RIGHT
               for t in title_para.paragraph_format.tab_stops) and
           "至今" not in body_para.text and "2026年" not in body_para.text,
           str((title_para.text, [t.alignment for t in title_para.paragraph_format.tab_stops],
                body_para.text[:60])))
        edu = _split_education(
            "洛阳理工学院 计算机科学与技术（本科） 2023年 9月 - 2027年 6月\n"
            "• 主修课程：计算机组成原理、操作系统")
        ok("教育行去掉残留项目符号并恢复分列",
           len(edu) == 2 and "•" not in edu[0] and "\t" in edu[0], str(edu))
        all_paras = list(docx_template._paragraphs(Document(io.BytesIO(raw))))
        expected_titles = (
            ("个人简历", "PERSONAL RESUME"),
            ("个人信息", "Personal information"),
            ("教育背景", "Educational background"),
            ("项目经历", "Project experience"),
            ("校园经历", "Campus experience"),
            ("荣誉证书", "Certificate"),
            ("自我评价", "Self-evaluation"),
        )
        def has_title(zh: str, en: str) -> bool:
            zh_bold = any(zh in p.text and any(r.bold for r in p.runs if zh in r.text)
                          for p in all_paras)
            en_bold = any(en in p.text and any(r.bold for r in p.runs if en in r.text)
                          for p in all_paras)
            return zh_bold and en_bold
        ok("每个标题带原版英文且中英文均加粗",
           all(has_title(zh, en) for zh, en in expected_titles),
           str([(p.text[:34], [(r.text[:12], r.bold) for r in p.runs if r.text.strip()])
                 for p in all_paras if p.text.strip() and len(p.text) < 40]))
        filled = docx_template.render(raw, {
            "name": "测试甲", "contact": "13800000009", "email": "a@example.com",
            "school": "测试大学", "age": "22岁", "politics": "共青团员",
            "target_role": "后端工程师"})
        boxes = [p.text for p in docx_template._textbox_paragraphs(Document(io.BytesIO(filled)))]
        ok("文本框姓名 / 联系方式已回填", any("姓名：测试甲" in x for x in boxes) and
           any("手机号码：13800000009" in x for x in boxes), str(boxes))
        ok("邮箱 / 院校 / 年龄 / 政治面貌各填各的",
           any("邮箱：a@example.com" in x for x in boxes) and
           any("毕业院校：测试大学" in x for x in boxes) and
           any("年龄：22岁" in x for x in boxes) and
           any("政治面貌：共青团员" in x for x in boxes), str(boxes))
        ok("填充后无残留占位符", "{{" not in "".join(
            p.text for p in docx_template._paragraphs(Document(io.BytesIO(filled)))))
        ok("填充不吞掉模板组件", vml(filled) == vml(raw), "%s -> %s" % (vml(raw), vml(filled)))
        empty_sections = docx_template.render(raw, {
            "name": "测试乙", "contact": "13800000009", "email": "a@example.com",
            "school": "测试大学", "age": "22岁", "politics": "",
            "target_role": "后端工程师", "education": "2023\t测试大学\t计算机",
            "experiences": ["经历一：做了事情"], "projects": [], "certificates": [],
            "summary": "熟悉 Python", "skills": "Python"}, hide_empty=True)
        empty_doc = Document(io.BytesIO(empty_sections))
        title_texts = [table.cell(0, 0).text for table in empty_doc.tables]
        ok("空章节的表格标题整块移除（不留空黑块）",
           "项目经历" not in title_texts and "荣誉证书" not in title_texts and
           "教育背景" in title_texts and "自我评价" in title_texts,
           str(title_texts))
        multi = docx_template.render(raw, RESUMES[2])
        ok("多段列表展开不复制 / 丢失组件", vml(multi) == vml(raw),
           "%s -> %s" % (vml(raw), vml(multi)))

        # 字体与对齐：中文不能落在 Times New Roman / Arial 的空 run 上；
        # 列表多段展开后必须保持同一对齐方式（原件校园经历曾右对齐导致错位）。
        def bad_cjk_font(data):
            bad = []
            for para in docx_template._paragraphs(Document(io.BytesIO(data))):
                for run in para.runs:
                    if not re.search(r"[\u4e00-\u9fff]", run.text):
                        continue
                    rpr = run._element.rPr
                    fonts = rpr.rFonts if rpr is not None else None
                    east = fonts.get(qn("w:eastAsia")) if fonts is not None else None
                    if east in (None, "Times New Roman", "Arial"):
                        bad.append((run.text[:18], east))
            return bad

        rich = docx_template.render(raw, {
            "target_role": "后端工程师",
            "summary": "简介：统一左边界",
            "education": "本科：统一左边界",
            "experiences": ["第一条：学习委员", "第二条：文艺部", "第三条：武术队"],
            "projects": ["项目一：接口设计", "项目二：数据看板"],
            "certificates": ["证书一：统一左边界"]})
        ok("中文不再用 Times / Arial 字体", not bad_cjk_font(rich),
           str(bad_cjk_font(rich)[:4]))
        exp_paras = [p for p in Document(io.BytesIO(rich)).paragraphs
                     if p.text.strip().startswith(("第一条", "第二条", "第三条"))]
        ok("校园经历多段全部左对齐",
           len(exp_paras) == 3 and all(p.paragraph_format.alignment == WD_ALIGN_PARAGRAPH.LEFT
                                       for p in exp_paras),
           str([(p.text[:8], p.paragraph_format.alignment) for p in exp_paras]))

        body_paras = [p for p in Document(io.BytesIO(rich)).paragraphs
                      if p.text.strip().startswith((
                          "项目一", "接口设计", "项目二", "数据看板",
                          "第一条：", "证书一：", "简介："))]
        indents = [(p.text[:6],
                    round(p.paragraph_format.left_indent.cm, 2) if p.paragraph_format.left_indent else None,
                    round(p.paragraph_format.right_indent.cm, 2) if p.paragraph_format.right_indent else None,
                    p.paragraph_format.alignment) for p in body_paras]
        ok("所有正文字段左边距与章节整体对齐",
           len(body_paras) == 7 and all(
               abs(x[1] - 1.4) < 0.05 and abs(x[2] - 1.13) < 0.05 and
               x[3] == WD_ALIGN_PARAGRAPH.LEFT for x in indents), str(indents))
        edu_head = next(p for p in Document(io.BytesIO(rich)).paragraphs
                        if p.text.strip().startswith("本科："))
        ok("教育首行恢复原版加粗与制表位",
           all(r.bold and r.font.size and r.font.size.pt == 13
               for r in edu_head.runs if r.text.strip()) and
           abs(edu_head.paragraph_format.left_indent.cm - 1.19) < 0.05 and
           len(edu_head.paragraph_format.tab_stops) == 2,
           str([(r.text[:10], r.bold, r.font.size.pt if r.font.size else None)
                 for r in edu_head.runs if r.text.strip()]))
        later_exp = [p for p in exp_paras
                     if p.text.strip().startswith(("第二条", "第三条"))]
        ok("校园经历后续条按原件收紧段前",
           len(later_exp) == 2 and all(
               p.paragraph_format.space_before is None or
               p.paragraph_format.space_before.cm == 0 for p in later_exp),
           str([(p.text[:8], p.paragraph_format.space_before)
                 for p in later_exp]))
        rich_doc = Document(io.BytesIO(rich))
        name_paras = [p for p in rich_doc.paragraphs
                      if p.text.strip().startswith(("项目一", "项目二"))]
        body_project = [p for p in rich_doc.paragraphs
                        if p.text.strip().startswith(("接口设计", "数据看板"))]
        ok("项目名加粗且正文另起一段",
           len(name_paras) == 2 and len(body_project) == 2 and
           all(any(r.bold for r in p.runs if r.text.strip()) for p in name_paras) and
           all(not any(r.bold for r in p.runs if r.text.strip()) for p in body_project),
           str([(p.text[:10], [(r.text[:8], r.bold) for r in p.runs])
                 for p in name_paras + body_project]))
        ok("项目正文段前间距模仿测试简历原件",
           all(abs(p.paragraph_format.space_before.cm - 0.175) < 0.02
               for p in body_project),
           str([p.paragraph_format.space_before.cm for p in body_project]))

        def multi_col(data):
            doc = Document(io.BytesIO(data))
            found = []
            for section in doc.element.iter(qn("w:sectPr")):
                cols = section.find(qn("w:cols"))
                if cols is None:
                    continue
                try:
                    count = int(cols.get(qn("w:num")) or "1")
                except (TypeError, ValueError):
                    count = 1
                if count > 1:
                    found.append(dict(cols.attrib))
            return found

        ok("列表展开后不再产生多栏分节", not multi_col(rich), str(multi_col(raw)))

        # 前置空 run 承载占位符的通用兜底：继承后面带字 run 的字体。
        probe = Document()
        para = probe.add_paragraph()
        first = para.add_run("")
        first.font.name = "Times New Roman"
        second = para.add_run("正文")
        second.font.name = "SimHei"
        second._element.rPr.rFonts.set(qn("w:eastAsia"), "SimHei")
        docx_template.set_run_text(first, "{{slot}}")
        buf = io.BytesIO()
        probe.save(buf)
        out = Document(io.BytesIO(docx_template.render(buf.getvalue(), {"slot": "填入内容"})))
        carrier = next(r for r in out.paragraphs[0].runs if "填入内容" in r.text)
        rpr = carrier._element.rPr
        fonts = rpr.rFonts if rpr is not None else None
        ok("空 run 承载时继承正文 run 字体",
           fonts is not None and fonts.get(qn("w:eastAsia")) == "SimHei",
           str(fonts.get(qn("w:eastAsia")) if fonts is not None else None))
        split = client.post("/api/resume-export", json={
            "template_id": "blue_photo_free", "name": "测试乙",
            "contact": "13800000008 / b@example.com", "target_role": "后端工程师",
            "summary": "简介乙"})
        ok("组合联系方式导出成功", split.status_code == 200, split.text[:120])
        if split.status_code == 200:
            split_boxes = [p.text for p in docx_template._textbox_paragraphs(
                Document(io.BytesIO(split.content)))]
            ok("旧组合串拆成手机号 / 邮箱两栏",
               any("手机号码：13800000008" in x for x in split_boxes) and
               any("邮箱：b@example.com" in x for x in split_boxes) and
               not any("手机号码：13800000008 /" in x for x in split_boxes), str(split_boxes))

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
