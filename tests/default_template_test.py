#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单一默认模板回归：事实清零 / 章节归位 / 空章节隐藏 / 话术提取闸门。"""
from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import docx_template  # noqa: E402
import local_vlm  # noqa: E402
import phrase_cards  # noqa: E402
import resume_templates as store  # noqa: E402
from docx import Document  # noqa: E402

import build_default_template as builder  # noqa: E402

PASS = FAIL = 0
HTML = (ROOT / "workbench.html").read_text(encoding="utf-8")


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def main():
    raw = (ROOT / "data" / "default_template" / "default.docx").read_bytes()
    ok("默认模板事实残留为零", builder.residual(raw) == [], str(builder.residual(raw)))
    slots = docx_template.scan(raw)
    want = ("name", "target_role", "contact", "summary", "education",
            "experiences", "skills", "projects", "certificates")
    ok("默认模板覆盖 9 个槽位", all(s in slots for s in want) and len(slots) == 9, str(slots))
    ids = [m["id"] for m in store.list_all()]
    ok("模板库保留默认模板并含用户示例模板",
       "default" in ids and "blue_photo_free" in ids and
       len(store.list_enabled()) == len(ids), str(ids))
    # 导出固定取 templates[0]，必须按 rank/score 而非 updated_at 排序：
    # 种子模板每次重建都会写入新时间戳，按时间排会把简化骨架顶到第一位，
    # 覆盖用户原本的精美排版（blue_photo_free rank/score=999）。
    first = (store.list_enabled() or [{}])[0].get("meta", {}).get("id")
    ok("导出默认模板为精美版 blue_photo_free", first == "blue_photo_free", str(first))

    doc = Document(io.BytesIO(raw))
    section = doc.sections[0]
    ok("模板为干净 A4（21×29.7cm）",
       round(section.page_width.cm, 1) == 21.0 and round(section.page_height.cm, 1) == 29.7,
       "%s x %s" % (section.page_width.cm, section.page_height.cm))
    ok("正文零空段落",
       all(p.text.strip() for p in docx_template._iter_paragraphs(doc)))
    texts = [p.text.strip() for p in doc.paragraphs]
    order = ["教育背景", "荣誉奖项", "项目经历", "工作经历", "专业技能", "个人简介"]
    ok("章节顺序固定且占位符紧随标题",
       all(texts.index(t) >= 0 and texts[texts.index(t) + 1].startswith("{{")
           for t in order) and [texts.index(t) for t in order] == sorted(texts.index(t) for t in order),
       str(texts))
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        xml = archive.read("word/document.xml")
    ok("模板零 Word 表格（含嵌套）",
       len(doc.tables) == 0 and xml.count(b"<w:tbl>") == 0,
       "doc.tables=%d xml=%d" % (len(doc.tables), xml.count(b"<w:tbl>")))
    ok("右上毕业照框固定 3.5×4.9cm 且无个人信息",
       b"zhiyin_graduation_photo_frame" in xml and b"3.5cm" in xml and
       b"4.9cm" in xml and "毕业照".encode() in xml and b"1956255" not in xml)
    identity = [p for p in doc.paragraphs if "：\t{{" in p.text]
    ok("身份信息为三行普通段落 + 制表位",
       len(identity) == 3 and
       all(p.paragraph_format.tab_stops for p in identity) and
       [p.text for p in identity] == ["姓名：\t{{name}}", "求职意向：\t{{target_role}}",
                                      "联系方式：\t{{contact}}"],
       str([p.text for p in identity]))
    edu_index = texts.index("教育背景")
    heading = doc.paragraphs[edu_index]
    ok("标题段前距加大到 12pt",
       heading.paragraph_format.space_before is not None and
       heading.paragraph_format.space_before.pt == 12,
       str(heading.paragraph_format.space_before))
    body = doc.paragraphs[edu_index + 1]
    ok("正文段后距加大且行距放宽",
       body.paragraph_format.space_after is not None and
       body.paragraph_format.space_after.pt == 7 and
       body.paragraph_format.line_spacing == 1.35,
       str(body.paragraph_format.space_after))
    ok("前端已删除单位名脱敏-还原链路",
       "rpRestoreOrgs" not in HTML and "RP.orgNames" not in HTML and "d.org_names" not in HTML)
    ok("导出直接用真名经历与项目（无还原函数）",
       "experiences:experiences" in HTML and "projects:cap20(f.projects)" in HTML)

    # 列表展开 + 空章节隐藏：多条目各占一段、空章节标题与占位符都隐藏。
    fields = {s: "值-" + s for s in want}
    fields["certificates"] = []
    fields["projects"] = ["项目一：做了A", "项目二：做了B"]
    fields["experiences"] = ["工作一", "工作二", "工作三"]
    filled = docx_template.render(raw, fields, hide_empty=True)
    out = Document(io.BytesIO(filled))
    out_texts = [p.text.strip() for p in out.paragraphs]
    hidden = lambda i: all(run.font.hidden is True for run in out.paragraphs[i].runs)
    empty_index = out_texts.index("荣誉奖项")
    ok("空章节标题与占位符隐藏", hidden(empty_index) and hidden(empty_index + 1),
       str(out_texts[:8]))
    # 项目按当前排版各占「标题段 + 正文段」两段（时间可挂标题行右上），不是一条一段。
    ok("2 条项目各占标题段与正文段",
       out_texts.count("项目一") == 1 and out_texts.count("做了A") == 1 and
       out_texts.count("项目二") == 1 and out_texts.count("做了B") == 1 and
       out_texts.index("做了A") == out_texts.index("项目一") + 1 and
       out_texts.index("做了B") == out_texts.index("项目二") + 1,
       str(out_texts))
    ok("3 条工作经历各占一段",
       all(out_texts.count("工作" + n) == 1 for n in ("一", "二", "三")), str(out_texts))
    proj_size = {r.font.size for p in out.paragraphs if p.text.startswith("项目一") or
                 p.text.startswith("项目二") for r in p.runs if r.font.size}
    ok("列表段落继承原字号样式", len(proj_size) == 1, str([s.pt for s in proj_size]))
    ok("身份信息与非空章节保持可见",
       not hidden(1) and not hidden(2) and not hidden(3) and
       not hidden(edu_index) and not hidden(edu_index + 1), str(out_texts[:8]))
    plain = docx_template.render(raw, fields)
    plain_doc = Document(io.BytesIO(plain))
    ok("默认渲染不改显隐（向后兼容）",
       not all(run.font.hidden for run in plain_doc.paragraphs[1].runs), "默认隐藏被打开")
    ok("单条列表不多出空段",
       [p.text for p in Document(io.BytesIO(
           docx_template.render(raw, {**fields, "projects": ["仅一条"]}))).paragraphs
        ].count("仅一条") == 1)

    # 上传闸门：残留样例事实的 DOCX 必须被拒。
    bad = Document()
    bad.add_paragraph("姓名：{{name}} 张xxx 2024")
    stream = io.BytesIO()
    bad.save(stream)
    try:
        store.validate_docx({"id": "bad_tpl", "name": "残留事实模板"}, stream.getvalue())
        ok("残留样例事实模板被拒", False)
    except store.TemplateRejected as exc:
        ok("残留样例事实模板被拒", "残留" in str(exc), str(exc))

    # 话术提取：只抽象句式，过同一套事实闸门。
    # 与提取接口同源：优先 default_source.txt，没有则回退到默认模板 DOCX 文本，
    # 不依赖某台机器上的临时文件路径。
    source = phrase_cards.ROOT / "sources" / "default_source.txt"
    template_raw = store.read_docx("default")
    if source.is_file():
        text = source.read_text(encoding="utf-8")[:12000]
    elif template_raw:
        text = "\n".join(p.text for p in Document(io.BytesIO(template_raw)).paragraphs
                         if p.text.strip())[:12000]
    else:
        text = ""
    if text:
        cards = phrase_cards.extract_from_text(text)
        ok("话术提取产出候选", bool(cards), str(len(cards)))
        clean = all(not re.search(r"\d|[A-Za-z]{2,}|张xxx|字节|阿里", c["pattern"]) for c in cards)
        ok("提取骨架无实体无数字", clean, str([c["pattern"] for c in cards[:3]]))
        ok("每类候选不超过上限", all(
            sum(1 for c in cards if c["type"] == t) <= phrase_cards.MAX_PER_TYPE
            for t in phrase_cards.TYPES))
    else:
        ok("话术提取源存在", False, str(source))

    # 接口层：提取接口必须管理员鉴权，且从话术源而非已清空的模板取文本。
    from fastapi.testclient import TestClient
    from unittest.mock import patch
    import auth
    import server
    admin_hash = auth.make_admin_hash("StrongPass2026")

    def _secret(key):
        return admin_hash if key == "ADMIN_PASSWORD_HASH" else None

    with patch.object(auth, "mode", return_value="required"), \
            patch("auth.secure_config.secret", side_effect=_secret):
        admin = TestClient(server.app)
        ok("管理员登录", admin.post("/api/auth/admin/login",
                                 json={"password": "StrongPass2026"}).status_code == 200)
        anon = TestClient(server.app)
        denied = anon.post("/api/admin/phrase-cards/extract", json={"source": "default"})
        ok("匿名提取被拒", denied.status_code in (401, 403), str(denied.status_code))
        resp = admin.post("/api/admin/phrase-cards/extract", json={"source": "default"})
        api_cards = resp.json().get("cards", [])
        ok("提取接口返回候选", resp.status_code == 200 and bool(api_cards), resp.text[:200])
        ok("接口候选无事实残留", all(
            not re.search(r"\d|[A-Za-z]{2,}", c["pattern"]) for c in api_cards))
        # 自定义卡必须过新闸门：带中文业务事实的旧卡已清理，库里只留内置骨架。
        stored = [c for c in phrase_cards.cards() if not c["builtin"]]
        ok("无中文事实残留的自定义卡", not stored,
           str([(c["id"], c["pattern"][:40]) for c in stored]))
        ok("内置骨架无实体无数字", all(
            not re.search(r"\d|[A-Za-z]{2,}", c["pattern"])
            for c in phrase_cards.cards()), str(len(phrase_cards.cards())))

    # 解析契约：教育细节 / 多联系方式走独立回填通道，画像仍零学校名；项目漏项明示。
    edu = local_vlm.coerce_education({
        "education": "本科", "education_detail": "某学校 计算机 2020-2023 综测5/121"})
    ok("教育细节独立回填且画像只留层次",
       edu == {"level": "本科", "detail": "某学校 计算机 2020-2023 综测5/121"})

    from fastapi.testclient import TestClient
    from unittest.mock import patch
    import server
    extract_client = TestClient(server.app)
    from auth_test_helper import register_session
    register_session(extract_client, tag="tpl")
    with patch.object(local_vlm, "extract", return_value={
            "education": "本科", "education_detail": "某学校 计算机", "contact": "13800000000 / a@b.com"}), \
            patch.object(local_vlm, "coerce_profile", return_value={
                "project_context": ["甲"], "skill_areas": [], "certificates": [], "honors": []}), \
            patch.object(local_vlm, "coerce_identity", return_value={
                "name": "", "contact": "13800000000 / a@b.com", "summary": ""}):
        parsed = extract_client.post("/api/local-vlm/extract", json={
            "mode": "text", "text": "项目简介：甲\n项目简介：乙"}).json()
    ok("项目漏项给出明确提示",
       any("只识别 1 个" in w for w in parsed.get("parse_warnings", [])),
       str(parsed.get("parse_warnings")))
    ok("多联系方式与教育细节随响应回填",
       "/" in parsed.get("resume_identity", {}).get("contact", "") and
       parsed.get("resume_education", {}).get("detail") == "某学校 计算机",
       str(parsed.get("resume_education")))

    # 政治面貌是枚举型事实：模型爱凭「应届生 / 年龄」猜，原文没写就必须留空。
    with patch.object(local_vlm, "extract", return_value={
            "name": "唐鸣雨", "politics": "中共预备党员", "contact": "19173330311"}), \
            patch.object(local_vlm, "coerce_profile", return_value={
                "project_context": [], "skill_areas": [], "certificates": [], "honors": []}):
        no_politics = extract_client.post("/api/local-vlm/extract", json={
            "mode": "text",
            "text": "姓名：唐鸣雨 手机号：19173330311 基本情况：男，22岁，2027届应届生"}).json()
        with_politics = extract_client.post("/api/local-vlm/extract", json={
            "mode": "text",
            "text": "姓名：唐鸣雨 政治面貌：共青团员 基本情况：男，22岁"}).json()
    ok("原文未写政治面貌不回填",
       no_politics["resume_identity"]["politics"] == "",
       str(no_politics["resume_identity"]))
    ok("原文明确的政治面貌照抄",
       with_politics["resume_identity"]["politics"] == "共青团员",
       str(with_politics["resume_identity"]))
    ok("图片模式无原文时只收窄到标准词",
       local_vlm.coerce_identity({"politics": "中共预备党员"})["politics"] == "中共预备党员" and
       local_vlm.coerce_identity({"politics": "大概率是党员吧"})["politics"] == "")

    # 年龄同样是原文型事实：模型爱凭应届 / 出生年份猜，原文没写就必须留空。
    with patch.object(local_vlm, "extract", return_value={
            "name": "唐鸣雨", "age": "22岁", "contact": "19173330311"}), \
            patch.object(local_vlm, "coerce_profile", return_value={
                "project_context": [], "skill_areas": [], "certificates": [], "honors": []}):
        no_age = extract_client.post("/api/local-vlm/extract", json={
            "mode": "text",
            "text": "姓名：唐鸣雨 手机号：19173330311 基本情况：男，2027届应届生"}).json()
        with_age = extract_client.post("/api/local-vlm/extract", json={
            "mode": "text",
            "text": "姓名：唐鸣雨 基本情况：男，22岁，2027届应届生"}).json()
        with_age_label = extract_client.post("/api/local-vlm/extract", json={
            "mode": "text", "text": "姓名：唐鸣雨 年龄：24"}).json()
    ok("原文未写年龄不回填", no_age["resume_identity"]["age"] == "",
       str(no_age["resume_identity"]))
    ok("原文明确的年龄照抄", with_age["resume_identity"]["age"] == "22岁",
       str(with_age["resume_identity"]))
    ok("原文年龄标签无单位时补齐岁", with_age_label["resume_identity"]["age"] == "24岁",
       str(with_age_label["resume_identity"]))
    ok("图片模式无原文时只接受数字年龄",
       local_vlm.coerce_identity({"age": "22岁"})["age"] == "22岁" and
       local_vlm.coerce_identity({"age": "刚毕业差不多二十二"})["age"] == "" and
       local_vlm.coerce_identity({"age": "19173330311"})["age"] == "")

    # 前端：用户侧固定默认模板，管理后台只替换默认模板，话术提取需人工确认。
    ok("年龄/政治面貌占位符只显示字段标题",
       'id="rpAge" placeholder="年龄"' in HTML and
       'id="rpPolitics" placeholder="政治面貌"' in HTML)
    ok("用户侧无模板下拉", 'id="rpTemplateHint"' in HTML and 'id="rpTemplate"' not in HTML)
    ok("导出固定 default 模板", "rpTemplate()" in HTML and "return RP.templates[0]||null" in HTML)
    ok("管理端上传固定 default", "fd.append('id','default')" in HTML)
    ok("管理端提供话术提取入口", 'id="phExtract"' in HTML and
       "/api/admin/phrase-cards/extract" in HTML)
    ok("事实串味拦截中文提示", "已拦截：润色含原文没有的事实" in HTML)

    # 9.3 结构化子字段：教育按原版排版三行（时间/学校/专业同段制表位分列）/ 技能荣誉逐条 / 简介逐句。
    from routers.resume_templates import _split_education, _split_lines
    edu = _split_education("2023.09-2027.06洛阳理工学院物联网工程综测排名：5/121主修课程：计算机网络、操作系统")
    ok("教育时间/学校专业/排名/课程三行分明",
       len(edu) == 3 and edu[0] == "2023.09-2027.06\t洛阳理工学院\t物联网工程" and
       edu[1] == "综测排名：5/121" and edu[2].startswith("主修课程"), str(edu))
    ok("教育缺项时整段保留不丢字",
       _split_education("本科 计算机科学与技术") == ["本科 计算机科学与技术"])
    ok("技能荣誉按分隔符逐条拆",
       _split_lines("Python、SQL, Excel；RAG") == ["Python", "SQL", "Excel", "RAG"])
    ok("简介按句号逐句拆",
       _split_lines("熟悉Python。做过项目！具备协作经验？", sentences=True) ==
       ["熟悉Python。", "做过项目！", "具备协作经验？"])
    ok("列表字段集合已含教育/技能/简介",
       {"education", "skills", "summary", "certificates", "experiences", "projects"} <=
       docx_template.LIST_FIELDS)

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
