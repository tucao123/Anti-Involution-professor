#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内容编排层单测：schema 白名单 / source_ref 可回溯 / used_cards 合法性 /
事实覆盖（含拆行）与新增拦截 / 强度升级 / item·section·整体回退 / 字段映射。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import layout_plan as lp
import phrase_cards
import server
from fastapi.testclient import TestClient
from routers import resume as resume_router
from routers import resume_templates as rt_router

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def plan(sections):
    return {"version": lp.VERSION, "sections": sections}


def section(key, mode, items):
    return {"key": key, "mode": mode, "items": items}


def item(text, ref, cards=None):
    return {"text": text, "source_ref": ref, "used_cards": cards or []}


SOURCES = {
    "summary": "熟悉 Python 与 SQL，做过用户行为分析与报表。",
    "skills": "Python, SQL, Excel",
    "experiences": ["使用 Python 完成用户分组统计，提升效率 30%"],
    "target_role": "数据分析实习生",
}
CARDS = [{"id": "builtin_skill_01", "enabled": True, "note": "技术栈只能填用户已有的词。"}]


def main():
    # ---- 编排计划改由代码组装：模型只做单句改写，不再写长 JSON ----
    import llm
    import local_vlm
    built = local_vlm.build_layout_plan({"summary": "熟悉 Python",
                                         "experiences": ["做过统计"], "skills": "SQL"})
    ok("代码组装 layout_plan_v1", built["version"] == lp.VERSION and
       [s["key"] for s in built["sections"]] == ["summary", "experiences", "skills"] and
       built["sections"][1]["items"][0]["source_ref"] == "experiences[0]", str(built))
    ok("线上只注册逐条短任务",
       llm.TASKS["resume_polish_line"] == local_vlm.POLISH_LINE_INSTRUCTION and
       "resume_layout_plan" not in llm.TASKS, str(llm.TASKS.keys()))

    # ---- schema / 结构闸门 ----
    ok("合法 version", lp.validate_plan(plan([]), SOURCES, CARDS)[0] is None)  # 空 sections 整体回退
    bad_version = {"version": "v9", "sections": [section("summary", "lines", [item("熟悉 Python 与 SQL", "summary")])]}
    ok("非法 version 整体回退", lp.validate_plan(bad_version, SOURCES, CARDS)[0] is None)
    ok("非 dict 整体回退", lp.validate_plan([], SOURCES, CARDS)[0] is None)

    illegal_key = plan([section("hobbies", "lines", [item("熟悉 Python 与 SQL", "summary")])])
    ok("section 白名单", lp.validate_plan(illegal_key, SOURCES, CARDS)[0] is None)
    illegal_mode = plan([section("summary", "table", [item("熟悉 Python 与 SQL", "summary")])])
    ok("mode 白名单", lp.validate_plan(illegal_mode, SOURCES, CARDS)[0] is None)

    bad_ref = plan([section("summary", "lines", [item("熟悉 Python 与 SQL", "job_profile[0]")])])
    ok("source_ref 白名单回退该节", lp.validate_plan(bad_ref, SOURCES, CARDS)[0] is None)
    oob_ref = plan([section("experiences", "bullets", [item("做过分析", "experiences[9]")])])
    ok("越界索引回退", lp.validate_plan(oob_ref, SOURCES, CARDS)[0] is None)

    # ---- 事实覆盖：整段对整段 ----
    good = plan([section("summary", "paragraph",
                         [item("熟悉 Python 与 SQL，做过用户行为分析与报表。", "summary")])])
    sections, status, report = lp.validate_plan(good, SOURCES, CARDS)
    ok("合法计划 status=ok", status == "ok" and sections and not report["items_fallback"], str(report))

    # 拆行：每行只带部分事实，section 级拼起来覆盖 → 通过
    split = plan([section("summary", "lines", [
        item("熟悉 Python 与 SQL", "summary"),
        item("做过用户行为分析与报表", "summary"),
    ])])
    sections, status, _ = lp.validate_plan(split, SOURCES, CARDS)
    ok("拆行事实覆盖通过", status == "ok" and len(sections[0]["items"]) == 2, str(status))

    # 拆行丢事实：整节回退
    lost = plan([section("summary", "lines", [item("熟悉 Python", "summary")])])
    sections, status, report = lp.validate_plan(lost, SOURCES, CARDS)
    ok("拆行丢事实整节回退", sections is None and report["codes"].get("FACT_COVERAGE", 0) == 1, str(report))

    # item 级新增事实被拦 → 该 item 回退原文
    new_fact = plan([section("experiences", "bullets", [
        item("使用 Python 完成用户分组统计，获得 AWS 认证 30%", "experiences[0]")
    ])])
    sections, status, report = lp.validate_plan(new_fact, SOURCES, CARDS)
    ok("新增专名被拦并回填原文",
       sections and "AWS" not in sections[0]["items"][0]["text"]
       and report["items_fallback"] == 1, str(report))

    # 新增数字被拦
    new_num = plan([section("experiences", "bullets", [
        item("使用 Python 完成用户分组统计，提升效率 95%", "experiences[0]")
    ])])
    sections, status, report = lp.validate_plan(new_num, SOURCES, CARDS)
    ok("新增数字被拦", report["items_fallback"] == 1 and "95" not in sections[0]["items"][0]["text"])

    # ---- 强度闸门 ----
    weak = {"experiences": ["参与用户行为分析，帮助整理报表"]}
    upgrade = plan([section("experiences", "bullets", [
        item("主导用户行为分析，独立负责报表", "experiences[0]")
    ])])
    sections, status, report = lp.validate_plan(upgrade, weak, CARDS)
    ok("强度升级被拦", report["codes"].get("STRENGTH", 0) == 1, str(report))

    # ---- 话术隔离 ----
    bad_card = plan([section("summary", "paragraph",
                            [item("熟悉 Python 与 SQL，做过用户行为分析与报表。", "summary", ["no_such_card"])])])
    ok("未知卡 id 回退", lp.validate_plan(bad_card, SOURCES, CARDS)[2]["codes"].get("CARD_UNKNOWN", 0) == 1)
    leak = plan([section("summary", "paragraph", [
        item("熟悉 Python 与 SQL，做过用户行为分析与报表。技术栈只能填用户已有的词。", "summary")])])
    ok("卡片 note 泄漏被拦", lp.validate_plan(leak, SOURCES, CARDS)[2]["codes"].get("NOTE_LEAK", 0) == 1)

    good_card = plan([section("summary", "paragraph",
                             [item("熟悉 Python 与 SQL，做过用户行为分析与报表。", "summary", ["builtin_skill_01"])])])
    sections, status, report = lp.validate_plan(good_card, SOURCES, CARDS)
    ok("合法卡 id 保留", status == "ok" and sections[0]["items"][0]["used_cards"] == ["builtin_skill_01"])

    # ---- 字段映射 ----
    base = {"education": ["2023.09-2027.06"], "summary": ["原句"]}
    mapped = lp.layout_plan_to_fields(sections, base)
    ok("计划覆盖 summary 为列表", isinstance(mapped.get("summary"), list) and mapped["summary"])
    ok("未覆盖字段沿用 base", mapped["education"] == ["2023.09-2027.06"])
    para = lp.layout_plan_to_fields([section("skills", "paragraph", [item("A", "skills"), item("B", "skills")])], {})
    ok("paragraph 合并为一条", para["skills"] == ["A B"])
    bullets = lp.layout_plan_to_fields([section("skills", "bullets", [item("A", "skills"), item("B", "skills")])], {})
    ok("bullets 逐条", bullets["skills"] == ["A", "B"])

    # ---- 接口契约 ----
    clean = {"target_role": "数据分析实习生", "summary": "熟悉 Python 与 SQL，做过用户行为分析与报表。",
             "experiences": ["使用 Python 完成用户分组统计，提升效率 30%"], "skills": "Python, SQL, Excel"}
    fake = {"polished": dict(clean), "diagnostics": [], "note": "仅调表达",
            "layout_plan": good}
    client = TestClient(server.app)
    with patch.object(resume_router.local_vlm, "polish", return_value=fake):
        resp = client.post("/api/resume-polish", json={**clean, "deep_layout": True})
    body = resp.json()
    ok("深度编排接口 200", resp.status_code == 200, resp.text[:200])
    ok("响应含 layout_plan/status", "layout_plan" in body and "layout_status" in body, str(body.keys()))
    ok("合法计划 status=ok", body.get("layout_status") == "ok", str(body.get("layout_status")))

    with patch.object(resume_router.local_vlm, "polish", return_value=fake):
        resp2 = client.post("/api/resume-polish", json=clean)  # 默认不深度编排
    ok("默认影子模式", resp2.status_code == 200 and resp2.json().get("layout_status") == "shadow")
    ok("影子模式不冒充采纳", resp2.json().get("applied_cards") == []
       and resp2.json().get("applied_by") == {}
       and resp2.json().get("phrases_used") == []
       and isinstance(resp2.json().get("recalled_cards"), list), resp2.text[:200])

    # 召回与采纳分离：召回卡进 few-shot，采纳只认通过闸门后的 used_cards。
    used_plan = plan([section("summary", "paragraph", [
        item("熟悉 Python 与 SQL，做过用户行为分析与报表。", "summary", ["builtin_skill_01"])])])
    fake_used = {**fake, "layout_plan": used_plan}
    recall = [{"id": "builtin_skill_01", "type": "skill_application",
               "pattern": "使用〔技术栈〕实现〔功能〕"}]
    with patch.object(resume_router.phrase_cards, "match", return_value=recall), \
            patch.object(resume_router.local_vlm, "polish", return_value=fake_used):
        resp3 = client.post("/api/resume-polish", json={**clean, "deep_layout": True})
    body3 = resp3.json()
    ok("采纳卡来自 used_cards", body3.get("recalled_cards") == ["builtin_skill_01"]
       and body3.get("applied_cards") == ["builtin_skill_01"]
       and body3.get("applied_by") == {"builtin_skill_01": "agent"}
       and body3.get("phrases_used") == ["builtin_skill_01"], resp3.text[:200])
    # 召回但模型没写进 used_cards：applied 必须为空。
    with patch.object(resume_router.phrase_cards, "match", return_value=recall), \
            patch.object(resume_router.local_vlm, "polish", return_value=fake):
        resp4 = client.post("/api/resume-polish", json={**clean, "deep_layout": True})
    body4 = resp4.json()
    ok("仅召回不算采纳", body4.get("recalled_cards") == ["builtin_skill_01"]
       and body4.get("applied_cards") == [], resp4.text[:200])

    # 4B 没填 used_cards：代码按骨架相似度做事后归因，必须标 inferred。
    infer_text = "使用 Python 与 SQL 实现用户行为分析，负责报表整理"
    fake_infer = {**fake, "layout_plan": plan([section("summary", "paragraph", [
        item(infer_text, "summary")])])}
    with patch.object(resume_router.phrase_cards, "match", return_value=recall), \
            patch.object(resume_router.local_vlm, "polish", return_value=fake_infer):
        resp5 = client.post("/api/resume-polish", json={**clean, "deep_layout": True})
    body5 = resp5.json()
    ok("空 used_cards 做事后归因", body5.get("applied_cards") == ["builtin_skill_01"]
       and body5.get("applied_by") == {"builtin_skill_01": "inferred"}, resp5.text[:200])

    # 4B 整段漏掉 layout_plan：仍从已过闸门的润色文本事后归因，不改导出版式。
    fake_no_plan = {"polished": {**clean, "experiences": [
        "使用 Python 与 SQL 实现用户行为分析，负责报表整理"]}, "diagnostics": [], "note": ""}
    with patch.object(resume_router.phrase_cards, "match", return_value=recall), \
            patch.object(resume_router.local_vlm, "polish", return_value=fake_no_plan):
        resp6 = client.post("/api/resume-polish", json={**clean, "deep_layout": True})
    body6 = resp6.json()
    ok("无计划时仍可事后归因", body6.get("layout_status") == "shadow"
       and body6.get("applied_cards") == ["builtin_skill_01"]
       and body6.get("applied_by") == {"builtin_skill_01": "inferred"}, resp6.text[:200])

    # 导出接口：带非法计划也不影响导出（服务端重校验 + 回退）
    # 必须 patch store 模块的 ROOT（router 里实际用的是 store.ROOT），否则污染真实模板库。
    import tempfile
    _orig_root = rt_router.store.ROOT
    rt_router.store.ROOT = Path(tempfile.mkdtemp(prefix="zhiyin-layout-"))
    from docx import Document
    d = Document()
    d.add_paragraph("{{name}} {{summary}} {{experiences}} {{skills}}")
    buf = __import__("io").BytesIO()
    d.save(buf)
    meta = rt_router.store.save_docx({"id": "layout_test", "name": "编排测试", "description": "",
                                      "enabled": True}, buf.getvalue())
    with patch.object(rt_router.auth, "mode", return_value="off"):
        with patch.object(rt_router.auth, "identity", return_value={"role": "personal", "sub": "u"}):
            with patch.object(rt_router.privacy, "audit", return_value={}):
                exp = client.post("/api/resume-export", json={
                    "template_id": meta["id"], "name": "测试", "target_role": "",
                    "summary": clean["summary"], "experiences": clean["experiences"],
                    "skills": clean["skills"], "layout_plan": bad_version})
    ok("非法计划导出仍 200", exp.status_code == 200, exp.text[:200])
    ok("导出 no-store", exp.headers.get("Cache-Control") == "no-store")
    rt_router.store.ROOT = _orig_root  # 恢复，避免污染同进程后续用例

    print("\n=== layout_plan_test: PASS %d FAIL %d ===" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
