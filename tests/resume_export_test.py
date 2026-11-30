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
        st = personal.post("/api/auth/wechat/authorize", json={}).json()["state"]
        personal.post("/api/auth/wechat/demo/confirm", json={"state": st})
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
    ok("解析入口位于简历润色页", HTML.count('class="btn btn-ghost geo parse-drop"') == 1
       and 'id="inParse"' in resume_view and 'parse-drop' in resume_view)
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
