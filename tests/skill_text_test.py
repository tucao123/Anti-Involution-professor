#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技能闸门回归：占位符清洗 + 仅原文技术栈回填 + 空章节隐藏。"""
from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import local_vlm  # noqa: E402
import resume_llm  # noqa: E402
import routers.resume_templates as rt_router  # noqa: E402
import server  # noqa: E402
import skill_text  # noqa: E402

PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def main():
    ok("占位符全部清洗为空", skill_text.normalize_skills("...、……、无、暂无、未填写、--") == "")
    ok("纯标点不算技能", skill_text.normalize_skills("。。。，、；") == "")
    ok("列表占位符被剔除并去重",
       skill_text.normalize_skills(["...", "无", "Python", "Python、SQL"], as_list=True) ==
       ["Python", "SQL"])
    ok("正常技能原样保留",
       skill_text.normalize_skills("RESTful API、GitHub Actions、Excel") ==
       "RESTful API、GitHub Actions、Excel")

    # 只要重点：剔除解析产生的泛化大类，只留具体技术名词并限量
    raw = ("Python、SQL 与数据库、JavaScript / 前端工程、工程规范与测试、"
           "Express、MySQL、HTML、JS、Linux、Git、前后端分离、回归测试")
    focused = skill_text.focus_skills(raw)
    ok("重点技能剔除泛化大类名",
       all(x not in focused for x in ("SQL 与数据库", "JavaScript / 前端工程", "工程规范与测试")),
       focused)
    ok("重点技能限量且保序", focused == "Python、Express、MySQL、HTML、JS、Linux、Git、前后端分离、回归测试", focused)
    ok("重点技能全是大类时返回空", skill_text.focus_skills("SQL 与数据库、机器学习 / 深度学习") == "")

    visible = skill_text.resume_visible_skills(
        ["SQL 与数据库", "机器学习 / 深度学习", "Excel"],
        ["用 Python + SQL 做数据看板，Excel 透视表复盘"])
    ok("解析可见技能剔除大类并回原文技术名词",
       visible == "Excel、Python、SQL" and "与数据库" not in visible, visible)

    profile = local_vlm.coerce_profile({"skills": ["...", "无", "Python", "Python、SQL", "暂无"]})
    names = [s["name"] for s in profile["skill_areas"]]
    ok("解析阶段不产出占位符技能",
       not any(x in names for x in ("...", "无", "暂无", "未填写")) and "Python" in names,
       str(names))
    # 解析链路：profile 的大类经 focus 后只剩具体技能，供润色页技能框一行回填
    parsed_focus = skill_text.focus_skills(names)
    ok("解析技能收窄后为一行重点", "Python" in parsed_focus and
       not any(x in parsed_focus for x in ("与数据库", " / ")), parsed_focus)
    aligned = local_vlm._align_polish(
        {"polished": {"summary": "x", "experiences": [], "skills": "..."}},
        {"summary": "x", "experiences": [], "skills": "Python、SQL"})
    ok("润色阶段占位符清空且保留原文技能",
       aligned["polished"]["skills"] == "Python、SQL", str(aligned["polished"]))

    # 解析入口回归：模型只给大类时，技能框也必须从用户原文明示技术名词回填。
    fake_run = {
        "data": {
            "skills": ["SQL 与数据库"],
            "experience_context": ["用 Python + SQL 做数据看板，Excel 透视表复盘"],
            "project_context": [],
            "target_role": "",
        },
        "model_mode": "local",
        "fallback_reason": None,
        "llm_status": {"api": {}, "local": {}},
    }
    client = TestClient(server.app)
    with patch.object(resume_llm, "run", return_value=fake_run):
        parsed = client.post("/api/local-vlm/extract", json={
            "mode": "text", "model_mode": "local",
            "text": "求职意向：数据分析师。用 Python + SQL 做数据看板，Excel 透视表复盘。"})
    ok("解析接口 200 且技能字段存在", parsed.status_code == 200 and
       "resume_skills" in parsed.json(), parsed.text[:200])
    shown = parsed.json().get("resume_skills", "") if parsed.status_code == 200 else ""
    ok("解析技能框可见具体名词且无大类",
       all(w in shown for w in ("Python", "SQL", "Excel")) and "与数据库" not in shown, shown)

    text = "用 Express、MySQL、HTML、CSS、JS、Linux、GitHub Actions、Excel 实现 RESTful API 与 Git 协作，做回归测试"
    stack = skill_text.extract_tech_stack([text])
    ok("技术栈只抽原文明确出现的词",
       all(w in stack for w in ("Express", "MySQL", "HTML", "CSS", "JS", "Linux",
                                "GitHub Actions", "Excel", "RESTful API", "Git")),
       str(stack))
    ok("回填不读岗位 JD 也不推断",
       skill_text.extract_tech_stack([{"target_role": "Python 工程师", "projects": ["做了看板"]}]) == [])

    # 导出边界：技能是占位符时，从用户原文回填；无原文技术名词则整节隐藏。
    original_root = rt_router.store.ROOT
    rt_router.store.ROOT = Path(tempfile.mkdtemp(prefix="zhiyin-skill-"))
    doc = Document()
    doc.add_paragraph("专业技能")
    doc.add_paragraph("{{skills}}")
    stream = io.BytesIO()
    doc.save(stream)
    meta = rt_router.store.save_docx(
        {"id": "skill_test", "name": "技能闸门测试", "description": "", "enabled": True},
        stream.getvalue())
    client = TestClient(server.app)
    base = {"template_id": meta["id"], "name": "测试", "target_role": "后端", "skills": "..."}

    def export(extra):
        with patch.object(rt_router.auth, "mode", return_value="off"), \
                patch.object(rt_router.auth, "identity", return_value={"role": "personal", "sub": "u"}), \
                patch.object(rt_router.privacy, "audit", return_value={}):
            return client.post("/api/resume-export", json={**base, **extra})

    filled = export({"experiences": ["项目用 Express、MySQL、RESTful API 完成看板"]})
    ok("占位符技能导出 200", filled.status_code == 200, filled.text[:200])
    out_doc = Document(io.BytesIO(filled.content))
    out_text = [p.text.strip() for p in out_doc.paragraphs]
    joined = " ".join(out_text)
    ok("原文技术栈回填到专业技能",
       all(w in joined for w in ("Express", "MySQL", "RESTful API")) and "..." not in joined,
       str(out_text))
    # 技能占一行：技能段落本身只有一段、多项以顿号连接；精确取「专业技能」标题后那段，
    # 不与经历正文（同样可能出现技术名词）混淆。
    skill_idx = out_text.index("专业技能") if "专业技能" in out_text else -1
    skill_para = out_text[skill_idx + 1] if skill_idx >= 0 and skill_idx + 1 < len(out_text) else ""
    ok("技能导出为一行（顿号连接不拆段）",
       bool(skill_para) and all(w in skill_para for w in ("Express", "MySQL")) and
       "、" in skill_para and "项目用" not in skill_para, str(out_text))

    empty = export({"experiences": ["组织班级学风建设"], "projects": [], "summary": ""})
    ok("占位符且无原文技术名词导出 200", empty.status_code == 200, empty.text[:200])
    empty_doc = Document(io.BytesIO(empty.content))
    hidden = lambda p: all(r.font.hidden is True for r in p.runs)
    ok("技能章节整节隐藏不再显示省略号",
       any(p.text.strip() == "专业技能" and hidden(p) for p in empty_doc.paragraphs) and
       "..." not in " ".join(p.text for p in empty_doc.paragraphs),
       str([p.text for p in empty_doc.paragraphs]))
    blank = export({"experiences": [], "projects": [], "summary": ""})
    ok("内容全空阻断导出且不编造", blank.status_code == 400 and
       blank.json().get("error") == "EMPTY_RESUME_FIELDS", blank.text[:200])
    rt_router.store.ROOT = original_root

    print("\n=== skill_text_test: PASS %d FAIL %d ===" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
