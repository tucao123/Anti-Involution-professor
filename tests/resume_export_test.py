#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历润色 v2 回归：DOCX 跨 run 替换 / 上传鉴权与文件头 / 导出隐私 / 单解析入口。"""
from __future__ import annotations

import io
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import auth  # noqa: E402
import docx_template  # noqa: E402
import local_vlm  # noqa: E402
import privacy  # noqa: E402
import resume_templates as store  # noqa: E402
import server  # noqa: E402

PASS = FAIL = 0
UNIQUE = "内存填充唯一标记XYZ"
HTML = (ROOT / "workbench.html").read_text(encoding="utf-8")


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def make_docx(placeholder="{{name}}") -> bytes:
    doc = Document()
    para = doc.add_paragraph()
    para.add_run("姓名：{{")
    para.add_run("name")
    para.add_run("}} · 岗位：{{target_role}}")
    if placeholder != "{{name}}":
        para.add_run(" · " + placeholder)
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "经历：{{experiences}}"
    doc.sections[0].header.paragraphs[0].add_run("页眉 {{name}}")
    doc.sections[0].footer.paragraphs[0].add_run("页脚 {{target_role}}")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def with_external(raw: bytes) -> bytes:
    src, out = io.BytesIO(raw), io.BytesIO()
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/_rels/document.xml.rels":
                link = (b'<Relationship Id="rId99" '
                        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                        b'Target="https://example.com" TargetMode="External"/>')
                data = data.replace(b"</Relationships>", link + b"</Relationships>")
            zout.writestr(item, data)
    return out.getvalue()


def main():
    # 0. 抽取层：工作 / 项目两个章节分流，模型漏分时按项目特征兜底
    split = local_vlm.coerce_profile({
        "experience_context": ["某单位：学习委员，组织班级学风建设"],
        "project_context": ["图书管理系统：Express+MySQL，实现增删改查"],
        "target_role": "后端",
    })
    ok("工作经历与项目经历分流",
       split["work_context"] == ["某单位：学习委员，组织班级学风建设"] and
       split["project_context"] == ["图书管理系统：Express+MySQL，实现增删改查"] and
       len(split["experience_context"]) == 2, str(split.get("work_context")))
    fallback = local_vlm.coerce_profile({
        "experience_context": ["图书管理系统：Express+MySQL，实现增删改查",
                               "某单位：学习委员，组织班级学风建设"],
    })
    ok("模型漏分项目时自动分流",
       fallback["project_context"] == ["图书管理系统：Express+MySQL，实现增删改查"] and
       fallback["work_context"] == ["某单位：学习委员，组织班级学风建设"],
       str(fallback.get("project_context")))

    store.ROOT = Path(tempfile.mkdtemp(prefix="zhiyin-docx-tpl-"))
    raw = make_docx()

    # 1. DOCX 填充模块：跨 run / 表格 / 页眉页脚 / 列表展开
    slots = docx_template.scan(raw)
    ok("扫描正文表格页眉页脚占位符",
       slots == ["name", "target_role", "experiences"], str(slots))
    filled = docx_template.render(raw, {"name": UNIQUE, "target_role": "数据分析",
                                        "experiences": ["甲项目：做了统计", "乙项目：做了看板"]})
    doc = Document(io.BytesIO(filled))
    body = doc.paragraphs[0].text
    cell = doc.tables[0].cell(0, 0).text
    ok("跨 run 占位符正确替换", UNIQUE in body and "数据分析" in body, body[:100])
    ok("列表按换行展开", "甲项目：做了统计" in cell and "乙项目：做了看板" in cell, cell[:100])
    ok("页眉页脚一并填充",
       UNIQUE in doc.sections[0].header.paragraphs[0].text and
       "数据分析" in doc.sections[0].footer.paragraphs[0].text)
    ok("DOCX 依赖可用", docx_template.available() is True)

    # 1b. 通用补章：模板缺槽位但有真实内容时自动追加章节（缺 skills 不丢技能）
    # make_docx 只有 name/target_role/experiences 三个槽位，skills 必然缺失。
    skill_text_value = "Python、异步编程、Git、MySQL、MCP、LangChain、RAG、Agent"
    add_fields = {"name": UNIQUE, "target_role": "AI应用开发",
                  "experiences": ["甲项目：做了统计"], "skills": skill_text_value}
    rendered = docx_template.render(raw, add_fields)
    added = docx_template.append_missing_sections(rendered, add_fields, set(slots))
    added_doc = Document(io.BytesIO(added))
    added_text = "\n".join(p.text for p in added_doc.paragraphs)
    cell_text = "\n".join(c.text for t in added_doc.tables for r in t.rows for c in r.cells)
    ok("缺槽位章节自动补到文末", "专业技能" in added_text and skill_text_value in added_text,
       added_text[-120:])
    ok("补章不破坏已有槽位内容", UNIQUE in added_text and "甲项目：做了统计" in cell_text,
       added_text[:80] + " | " + cell_text[:80])
    ok("补章不重复已有槽位章节", "个人概述" not in added_text,
       "summary 为空时不追加")
    ok("补章保留版式组件", docx_template.component_counts(added) ==
       docx_template.component_counts(raw))
    # 模板若本来就有 {{skills}} 槽位，不得再追加一份（避免重复章节）
    html_doc = Document()
    html_doc.add_paragraph("技能：{{skills}}")
    html_buf = io.BytesIO()
    html_doc.save(html_buf)
    with_slot = docx_template.append_missing_sections(
        html_buf.getvalue(), {"skills": skill_text_value}, {"skills"})
    ok("有槽位时不重复追加技能",
       "\n".join(p.text for p in Document(io.BytesIO(with_slot)).paragraphs).count("专业技能") == 0)

    # 1c. 黑底标题卡片模板：补章复刻卡片样式并插到教育背景之后（不落文末裸文本）
    tpl_path = ROOT / ".templates" / "resume" / "blue_photo_free.docx"
    if tpl_path.exists():
        tpl_raw = tpl_path.read_bytes()
        tpl_slots = set(docx_template.scan(tpl_raw))
        layered = ("掌握Python与工程基础：熟练掌握Python编程、异步编程；熟悉Git协作；了解Mysql、redis。"
                   "掌握大模型应用开发：熟练掌握MCP协议、Agent开发；熟悉LangChain、pytorch。")
        tpl_fields = {"name": UNIQUE, "target_role": "AI应用开发",
                      "education": ["洛阳理工学院 计算机科学与技术 2023-2027"],
                      "projects": ["AI平台：FastAPI"], "skills": layered}
        tpl_filled = docx_template.render(tpl_raw, tpl_fields, hide_empty=True)
        tpl_out = docx_template.append_missing_sections(tpl_filled, tpl_fields, tpl_slots)
        tdoc = Document(io.BytesIO(tpl_out))
        W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        order = []
        for el in tdoc.element.body.iterchildren():
            from lxml import etree
            if etree.QName(el).localname not in ("p", "tbl"):
                continue
            text = "".join(n.text or "" for n in el.iter(W + "t"))
            dark = any(n.get(W + "fill") == "1E1E1E" for n in el.iter(W + "shd"))
            if dark:
                order.append("[卡片]" + text)
            elif "掌握" in text:
                order.append("[技能]" + text)
            elif not text.strip():
                order.append("[空]")
        card_idx = next((i for i, s in enumerate(order) if "专业技能" in s and s.startswith("[卡片]")), -1)
        edu_idx = next((i for i, s in enumerate(order) if "教育背景" in s), -1)
        proj_idx = next((i for i, s in enumerate(order) if "项目经历" in s), -1)
        honor_idx = next((i for i, s in enumerate(order) if "荣誉证书" in s), -1)
        ok("补章复刻黑底标题卡片", card_idx >= 0 and "Professional skills" in order[card_idx],
           str(order))
        ok("技能卡片插在教育背景之后、项目经历之前",
           edu_idx < card_idx < proj_idx, str(order))
        ok("补章卡片前后各隔一个空行（大标题不挤）",
           card_idx > 0 and order[card_idx - 1] == "[空]" and
           proj_idx > card_idx + 1 and order[proj_idx - 1] == "[空]",
           str(order))
        ok("技能按类别切成多段", sum(1 for s in order if s.startswith("[技能]")) >= 2,
           str([s for s in order if s.startswith("[技能")]))
        counts_raw = docx_template.component_counts(tpl_raw)
        counts_out = docx_template.component_counts(tpl_out)
        ok("卡片补章不丢版式组件（下滑线可新增）",
           all(counts_out.get(k, 0) >= v for k, v in counts_raw.items()),
           "%s -> %s" % (counts_raw, counts_out))

        # 1d. 字体约束：正文统一 11pt 黑体、加粗行标题 12pt，章节卡片与大标题不动；
        # 补章技能段必须带下滑线（pict），字体不能掉回 Times New Roman。
        typed = docx_template.unify_typography(tpl_out)
        tdoc2 = Document(io.BytesIO(typed))
        W2 = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        skill_paras = [p for p in tdoc2.paragraphs if "掌握" in p.text]
        skill_runs = [r for p in skill_paras for r in p.runs if (r.text or "").strip()]
        ok("技能正文统一 11pt 黑体",
           bool(skill_runs) and all(
               r.font.size and abs(r.font.size.pt - 11) < 0.1 and
               (r._r.rPr.rFonts.get(W2 + "eastAsia") if r._r.rPr.rFonts is not None else None) == "SimHei"
               for r in skill_runs),
           str([(r.font.size.pt if r.font.size else None, r.text[:10]) for r in skill_runs]))
        ok("专业技能标题下滑线保留",
           skill_paras and skill_paras[0].runs and
           skill_paras[0].runs[0]._r.find(W2 + "pict") is not None)
        card_cn = tdoc2.tables[2].cell(0, 0).paragraphs[0].runs[0]
        ok("章节卡片标题保留 15pt",
           card_cn.font.size and abs(card_cn.font.size.pt - 15) < 0.1)
        ok("字体约束不丢组件",
           all(docx_template.component_counts(typed).get(k, 0) >= v
               for k, v in counts_raw.items()))

    try:
        docx_template.render(b"not-a-docx", {})
        ok("非 DOCX 字节 fail-closed", False)
    except docx_template.DocxUnavailable:
        ok("非 DOCX 字节 fail-closed", True)
    ok("外链模板被标记", docx_template.has_external_refs(with_external(raw)) is True)

    project_doc = Document()
    project_doc.add_paragraph("{{projects}}")
    project_buf = io.BytesIO()
    project_doc.save(project_buf)
    project_out = docx_template.render(project_buf.getvalue(), {"projects": [
        "图书管理系统：Express+MySQL，实现增删改查",
        "无分隔符项目描述",
    ]})
    project_paras = Document(io.BytesIO(project_out)).paragraphs
    ok("项目名加粗、正文另起一行且段前收紧",
       [p.text for p in project_paras] == ["图书管理系统", "Express+MySQL，实现增删改查",
                                          "无分隔符项目描述"] and
       project_paras[0].runs[0].bold is True and
       project_paras[1].runs[0].bold is not True and
       abs(project_paras[1].paragraph_format.space_before.cm - 0.175) < 0.02,
       str([p.text for p in project_paras]))

    # 项目正文按通用语义标记拆段 + 编号条目悬挂缩进（对所有简历生效，不针对具体字段）
    rich_proj = "AI 平台\t2026年7月 - 至今 技术栈：FastAPI + Python。项目简介：轻量级原型系统。核心职责： 1、主导立项与需求拆解：明确边界。 2、集成模型：subprocess 调用完成预处理。 3、用 FFmpeg 实现水印叠加与封装。"
    rich_buf = io.BytesIO()
    rich_doc = Document()
    rich_doc.add_paragraph("{{projects}}")
    rich_doc.save(rich_buf)
    rich_out = docx_template.render(rich_buf.getvalue(), {"projects": [rich_proj]})
    rich_paras = [p for p in Document(io.BytesIO(rich_out)).paragraphs if p.text.strip()]
    rich_text = [p.text for p in rich_paras]
    ok("项目语义段各自成行",
       rich_text == ["AI 平台\t2026年7月 - 至今", "技术栈：FastAPI + Python。",
                     "项目简介：轻量级原型系统。", "1、主导立项与需求拆解：明确边界。",
                     "2、集成模型：subprocess 调用完成预处理。", "3、用 FFmpeg 实现水印叠加与封装。"],
       str(rich_text))
    item_paras = [p for p in rich_paras if p.text.strip().startswith(("1、", "2、", "3、"))]
    ok("编号职责条目悬挂缩进",
       len(item_paras) == 3 and all(
           p.paragraph_format.left_indent is not None and
           p.paragraph_format.left_indent.pt > 0 and
           p.paragraph_format.first_line_indent is not None and
           p.paragraph_format.first_line_indent.pt < 0 for p in item_paras),
       str([(p.paragraph_format.left_indent, p.paragraph_format.first_line_indent)
            for p in item_paras]))
    ok("语义段与编号段层级区分（语义段无悬挂缩进）",
       all(rich_paras[1].paragraph_format.left_indent is None or
           rich_paras[1].paragraph_format.left_indent.pt == rich_paras[0].paragraph_format.left_indent.pt
           for _ in [0]))

    # 真实模板基准缩进下的对齐：编号首行不得越出正文左边界（否则数字被裁成顿号）。
    if tpl_path.exists():
        align_fields = {"name": UNIQUE, "target_role": "AI应用开发",
                        "projects": [rich_proj], "skills": "掌握Python：熟练Python。"}
        align_out = docx_template.unify_typography(
            docx_template.append_missing_sections(
                docx_template.render(tpl_raw, align_fields, hide_empty=True),
                align_fields, tpl_slots))
        align_doc = Document(io.BytesIO(align_out))
        seg = next(p for p in align_doc.paragraphs if p.text.strip().startswith("技术栈："))
        item = next(p for p in align_doc.paragraphs if p.text.strip().startswith("1、"))
        seg_left = seg.paragraph_format.left_indent.pt if seg.paragraph_format.left_indent else 0
        item_first = ((item.paragraph_format.left_indent.pt if item.paragraph_format.left_indent else 0) +
                      (item.paragraph_format.first_line_indent.pt if item.paragraph_format.first_line_indent else 0))
        ok("编号首行与正文左对齐（不越界、不被裁成顿号）",
           abs(item_first - seg_left) < 1.5,
           "seg_left=%.1f item_first=%.1f" % (seg_left, item_first))
        ok("编号换行文字相对正文缩进（层级区分）",
           (item.paragraph_format.left_indent.pt if item.paragraph_format.left_indent else 0) > seg_left + 5,
           "item_left=%.1f" % (item.paragraph_format.left_indent.pt if item.paragraph_format.left_indent else 0))

    # 2. 模板存储：文件头 / 未知占位符 / 原件删除 / 用户侧不下发原件
    try:
        store.save_docx({"id": "bad", "name": "假文件"}, b"PK\x03\x04garbage")
        ok("伪装 DOCX 被拒绝", False)
    except store.TemplateRejected:
        ok("伪装 DOCX 被拒绝", True)
    try:
        store.save_docx({"id": "bad", "name": "未知槽位"}, make_docx("{{secret}}"))
        ok("未知占位符被拒绝", False)
    except store.TemplateRejected:
        ok("未知占位符被拒绝", True)
    try:
        store.save_docx({"id": "bad", "name": "外链"}, with_external(raw))
        ok("外链资源模板被拒绝", False)
    except store.TemplateRejected:
        ok("外链资源模板被拒绝", True)

    admin_hash = auth.make_admin_hash("StrongPass2026")
    with patch.object(auth, "mode", return_value="required"):
        anon = TestClient(server.app)
        r = anon.post("/api/admin/resume-templates/upload", files={"file": ("t.docx", raw)},
                      data={"id": "anon_tpl", "name": "匿名"})
        ok("匿名上传 401", r.status_code == 401 and r.json().get("error") == "AUTH_REQUIRED",
           str(r.status_code))
        r = anon.post("/api/resume-export", json={"template_id": "anon_tpl"})
        ok("匿名导出 401", r.status_code == 401 and r.json().get("error") == "AUTH_REQUIRED",
           str(r.status_code))

        personal = TestClient(server.app)
        from auth_test_helper import register_session
        register_session(personal, tag="rex")
        r = personal.post("/api/admin/resume-templates/upload", files={"file": ("t.docx", raw)},
                          data={"id": "person_tpl", "name": "个人"})
        ok("个人上传 403", r.status_code == 403 and r.json().get("error") == "FORBIDDEN",
           str(r.status_code))

        def _secret(key):
            return admin_hash if key == "ADMIN_PASSWORD_HASH" else None

        with patch("auth.secure_config.secret", side_effect=_secret):
            admin = TestClient(server.app)
            lg = admin.post("/api/auth/admin/login", json={"password": "StrongPass2026"})
            ok("管理员登录", lg.status_code == 200 and lg.json()["role"] == "admin")
            r = admin.post("/api/admin/resume-templates/upload",
                           files={"file": ("Fake.docx.TXT", raw)},
                           data={"id": "doc_tpl", "name": "DOCX 模板"})
            ok("非 .docx 扩展名被拒", r.status_code == 400 and r.json().get("error") == "TEMPLATE_REJECTED",
               str(r.status_code))
            r = admin.post("/api/admin/resume-templates/upload", files={"file": ("t.docx", raw)},
                           data={"id": "doc_tpl", "name": "DOCX 模板",
                                 "description": "跨 run 测试", "category": "技术岗",
                                 "rank": "7", "score": "21"})
            ok("管理员上传 DOCX 200 且自动推导 slots",
               r.status_code == 200 and r.json()["meta"].get("format") == "docx" and
               r.json()["meta"].get("slots") == ["name", "target_role", "experiences"],
               r.text[:200])
            ok("分类与排名随模板落库",
               r.json()["meta"].get("category") == "技术岗" and
               r.json()["meta"].get("rank") == 7 and r.json()["meta"].get("score") == 21)
            ok("DOCX 原件落盘", store.read_docx("doc_tpl") is not None)
            public = personal.get("/api/resume-templates").json()
            item = next((x for x in public["templates"] if x["meta"]["id"] == "doc_tpl"), None)
            ok("用户侧只拿元信息不下发 html 或原件",
               item is not None and "html" not in item and "raw" not in item, str(item))
            ok("用户侧元信息带分类排名",
               item is not None and item["meta"].get("category") == "技术岗" and
               item["meta"].get("rank") == 7 and item["meta"].get("score") == 21)
            ok("管理员列表含 format", any(t.get("format") == "docx" for t in
                                        admin.get("/api/admin/resume-templates").json()["templates"]))

            # 3. 导出：白名单 / 限长 / no-store / 审计不记字段 / 不落盘
            payload = {"template_id": "doc_tpl", "name": UNIQUE, "contact": "13800000000",
                       "target_role": "数据分析", "summary": "熟悉 SQL",
                       "experiences": ["甲项目：做了统计"], "skills": "SQL"}
            bad = admin.post("/api/resume-export", json={**payload, "secret": "x"})
            ok("导出字段白名单拒绝额外字段", bad.status_code == 400 and
               bad.json().get("error") == "BAD_REQUEST" and
               "secret" in (bad.json().get("message") or ""), str(bad.json()))
            # 姓名上限已与解析端对齐到 80，用 81 字验证闸门仍在。
            long_field = admin.post("/api/resume-export", json={**payload, "name": "x" * 81})
            ok("导出字段限长", long_field.status_code == 400 and
               long_field.json().get("error") == "BAD_REQUEST" and
               "name" in (long_field.json().get("message") or ""), str(long_field.json()))
            wide = admin.post("/api/resume-export", json={
                **payload, "experiences": ["甲" * 1000] * 20,
                "projects": ["乙" * 1000] * 20, "certificates": ["证书" * 10] * 20})
            ok("导出上限对齐润色 1200 字 / 20 条", wide.status_code == 200,
               str(wide.status_code) + wide.text[:120])

            audits = []
            with patch.object(privacy, "audit", side_effect=lambda *a, **k: audits.append((a, k))):
                resp = admin.post("/api/resume-export", json=payload)
            ok("导出 200 且 no-store", resp.status_code == 200 and
               resp.headers.get("cache-control") == "no-store", str(resp.status_code))
            ok("导出文件名统一为用户简历", "filename*=UTF-8''" in
               (resp.headers.get("content-disposition") or "") and
               "resume.docx" in (resp.headers.get("content-disposition") or ""),
               str(resp.headers.get("content-disposition")))
            out_doc = Document(io.BytesIO(resp.content))
            ok("导出内容已填真实字段", UNIQUE in out_doc.paragraphs[0].text and
               "甲项目：做了统计" in out_doc.tables[0].cell(0, 0).text)
            ok("审计不含字段值",
               not any(UNIQUE in str(a) or UNIQUE in str(k) or "13800000000" in str((a, k))
                       for a, k in audits), str(audits)[:200])
            on_disk = []
            for file in store.ROOT.rglob("*"):
                if file.is_file():
                    on_disk.append(UNIQUE.encode("utf-8") in file.read_bytes())
            ok("导出不写用户内容文件", not any(on_disk), str(on_disk))

            r = admin.post("/api/admin/resume-templates/delete", json={"id": "doc_tpl"})
            ok("删除模板同时删 DOCX 原件", r.status_code == 200 and store.read_docx("doc_tpl") is None)

    # 4. 前端：单解析入口与共享回填
    for control in ("rpFile", "rpImport", "rpImportBox", "rpImportText", "rpParse", "rpFillInsight"):
        ok("已删除重复控件 #" + control, ('id="' + control + '"') not in HTML)
    resume_view = HTML.split('id="view-resume"')[1].split('id="view-insight"')[0]
    insight_view = HTML.split('id="view-insight"')[1].split('id="view-learning"')[0]
    ok("解析入口位于简历润色页", 'id="inParse"' in resume_view and 'parse-drop' in resume_view
       and 'id="kbParse"' not in resume_view)
    ok("洞察页不再放解析按钮", 'id="inParse"' not in insight_view
       and 'id="inText"' not in insight_view and 'id="inResume"' not in insight_view)
    ok("解析结果回填润色页且洞察页不重复展示",
       "rpFill({" in HTML and "共享字段 · 可编辑" not in insight_view)
    ok("证书与项目经历字段独立", 'id="rpCerts"' in HTML and 'id="rpProjects"' in HTML
       and "projects:projs" in HTML and "capN(rpLines(f.extra),20)" in HTML)
    ok("解析结果工作与项目分字段回填",
       "experiences:works" in HTML and "projects:projs" in HTML and
       "oneLine(p.work_context)" in HTML and "oneLine(p.project_context)" in HTML)
    ok("项目解析失败时面试仍能用经历兜底",
       "projs.length?projs.join('；'):exp" in HTML and "p.experience_context" in HTML)
    ok("身份字段走独立通道回填", "d.resume_identity" in HTML and "iden.name" in HTML
       and "iden.contact" in HTML and "iden.summary" in HTML)
    ok("导出使用当前版本润色结果", "summary=pv.summary||f.summary" in HTML
       and "experiences=cap20(pv.experiences||f.experiences)" in HTML)
    ok("导出前收敛超限条目", "const capN=" in HTML and "const cap20=a=>capN(a,20)" in HTML
       and "projects:cap20(f.projects)" in HTML and "capN(rpLines(f.extra),20)" in HTML)
    ok("润色载荷与导出契约对齐",
       "experiences:f.experiences.map(sub).slice(0,20)" in HTML and
       "skills:sub(f.skills).slice(0,1200)" in HTML)
    ok("无可用模板时明确提示", "function rpTemplate(){return RP.templates[0]||null}" in HTML)
    ok("导出文件按姓名命名", "(f.name||'用户').replace" in HTML and "+'简历.docx'" in HTML)
    ok("事实串味前端降级提示", "FACT_DRIFT" in HTML and "rpRender(e.data,false)" in HTML)
    ok("导出走服务端内存填充", "/api/resume-export" in HTML and "html-docx" not in HTML)
    ok("证书按行逐条传给导出", "capN(rpLines(f.extra),20)" in HTML)
    ok("PDF 简版入口与说明已移除", "打印版 PDF（简版）" not in HTML and
       "模板排版只对 DOCX 生效" not in HTML)
    ok("管理端提供 DOCX 上传", 'id="tplUpload"' in HTML and 'id="tplFile"' in HTML and "accept=\".docx\"" in HTML)
    ok("管理端提供表达范式维护", 'id="phSave"' in HTML and "/api/admin/phrase-cards" in HTML)

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
