#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全流程端到端回归：注册 → 解析 → 润色 → 导出 → 洞察 → 面试 → 学习。

不依赖 BFF 进程、Ollama 或 Qdrant：TestClient 直接跑 server.app，
模型调用替换为确定性假数据，只验证链路契约与耗时基线。
真实模型冷启动性能另见末尾 smoke 分支（探测不到本地模型时如实跳过）。
"""
from __future__ import annotations

import io
import json
import os
import random
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import agents.models as agent_models  # noqa: E402
import auth  # noqa: E402
import hybrid  # noqa: E402
import llm  # noqa: E402
import local_vlm  # noqa: E402
import resume_templates as store  # noqa: E402
import server  # noqa: E402

PASS = FAIL = 0
SLO_STEP = 3.0          # mock 路径单步基线：慢于此说明链路里混入了真实网络调用
SLO_TOTAL = 15.0        # 全流程基线（与冷启动目标对齐）
TIMINGS: dict[str, float] = {}
TEMPLATE_ID = "fullflow_e2e_tpl"

ROLE = "后端开发工程师"
PROJECT = "课程签到系统：使用 Python 与 MySQL 开发后端接口，完成数据表设计与联调。"
SKILLS = ["Python", "SQL", "FastAPI"]

EXTRACT = {
    "name": "", "contact": "", "phone": "", "email": "", "school": "",
    "age": "", "politics": "",
    "summary": "熟悉 Python 与 SQL，做过后端接口项目。",
    "education_detail": "某某大学 计算机科学与技术 本科",
    "target_role": ROLE, "salary_expectation": "", "major": "计算机科学与技术",
    "education": "本科", "certificates": [], "honors": [], "skills": SKILLS,
    "experience_context": ["负责后端接口开发，使用 Python 完成联调"],
    "project_context": ["课程签到系统：Python+MySQL，完成数据表设计"],
    "level_hint": "junior",
}

MOCK_LLM = {
    "insight": {
        "reading": "这个岗位主要看你能不能把项目讲清楚，重点放在后端接口与数据库。",
        "focus": ["补学 SQL", "整理项目", "练习表达"],
    },
    "learning_path": {
        "role": ROLE, "note": "按岗位方向给出通用学习顺序，未引用企业样本。",
        "stacks": [
            {"name": "Python", "why": "岗位项目里用于写后端接口与数据处理", "step": 1},
            {"name": "SQL", "why": "数据表设计与查询是后端岗位的基本功", "step": 2},
        ],
    },
    "interview_question": {"question": "请讲一个你做过的后端接口项目。"},
    "answer_feedback": {"feedback": "背景说清了，动作还可以更具体。", "tip": "再补一句可核对的产出。"},
    "report": {
        "advice": ["按背景、动作、结果三段组织回答。"],
        "anchors": ["补充一个可核对的项目产出。"],
    },
}


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def fake_invoke(messages, schema):
    if getattr(schema, "__name__", "") == "PolishLine":
        src = str(messages[1]["content"]).split("原文：", 1)[1].splitlines()[0]
        return {"text": "改后：" + src}
    return dict(EXTRACT)


def fake_generate(task, payload, connection=None):
    return dict(MOCK_LLM[task])


def fake_structured(task, system_prompt, instruction, payload, connection=None):
    return {"ok": True, "data": dict(MOCK_LLM[task]), "provider": "mock",
            "credential_scope": "mock", "model": "mock"}


def fake_for_interview(payload, top_k=6, focus="", stage="", mode="standard",
                       gaps=None, strict_talk=False):
    """本 E2E 锁字段链路；话术证据固定给一条，面试严格路不再靠内置兜底。"""
    job = [{"kind": "job_info", "title": "岗位证据", "text": "岗位要求", "source": "mock"}]
    talk = [{"kind": "interview_talk", "title": "追问结构", "text": "追问证据", "source": "mock"}]
    return {"ok": True, "agent": "interview_expert", "materials": job + talk,
            "job_materials": job, "talk_materials": talk, "count": 2, "gaps": [],
            "trace": {"scene": "interview", "stage": stage, "mode": mode, "queries": ["mock"]},
            "disclaimer": "mock"}


def timed(name: str, fn):
    start = time.perf_counter()
    value = fn()
    TIMINGS[name] = round(time.perf_counter() - start, 3)
    ok(name + " 在 mock 耗时基线内", TIMINGS[name] < SLO_STEP, "%.2fs" % TIMINGS[name])
    return value


def make_template() -> bytes:
    doc = Document()
    doc.add_paragraph("姓名：{{name}} · 岗位：{{target_role}}")
    doc.add_paragraph("概述：{{summary}}")
    doc.add_paragraph("技能：{{skills}}")
    doc.add_paragraph("经历：{{experiences}}")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def main() -> int:
    client = TestClient(server.app)
    raw_template = make_template()
    total_start = time.perf_counter()

    # 检索层用空命中替换：真实 Qdrant 不可达时每次查询要等网络超时，
    # 与本测试要验证的模型/字段链路无关；面试话术证据改为固定 mock（严格路不再内置兜底）。
    empty_search = lambda *a, **k: {"hits": [], "backends": {"dense": "mocked"}}
    with patch.object(local_vlm, "_invoke_model", side_effect=fake_invoke), \
         patch.object(llm, "generate", side_effect=fake_generate), \
         patch.object(agent_models, "structured_call", side_effect=fake_structured), \
         patch("agents.insight_graph.structured_call", side_effect=fake_structured), \
         patch("agents.learning_graph.structured_call", side_effect=fake_structured), \
         patch("agents.interview_graph.structured_call", side_effect=fake_structured), \
         patch.object(hybrid, "search", side_effect=empty_search), \
         patch.object(hybrid, "for_interview", side_effect=fake_for_interview):
        # 1. 注册 / 登录
        user = "ff_%d" % random.randint(100000, 999999)
        def register():
            return client.post("/api/auth/register",
                               json={"identifier": user, "password": "Test@12345"})
        r = timed("注册", register)
        ok("注册成功", r.status_code == 200, "%s %s" % (r.status_code, r.text[:200]))
        def login():
            return client.post("/api/auth/password/login",
                               json={"identifier": user, "password": "Test@12345"})
        r = timed("登录", login)
        ok("登录成功", r.status_code == 200, "%s %s" % (r.status_code, r.text[:200]))

        # 2. 解析：两个入口返回同一 schema
        text = "姓名：张三 手机号：13800000000 项目简介：" + PROJECT
        def extract():
            return client.post("/api/local-vlm/extract", json={"mode": "text", "text": text})
        r = timed("解析", extract)
        ok("本地解析入口 200", r.status_code == 200, "%s %s" % (r.status_code, r.text[:200]))
        a = r.json()
        r2 = timed("历史解析入口", lambda: client.post(
            "/api/resume/parse-text", json={"text": text}))
        ok("历史入口 200", r2.status_code == 200, "%s" % r2.status_code)
        b = r2.json()
        ok("两个解析入口 schema 一致", set(a) == set(b),
           "only_a=%s only_b=%s" % (sorted(set(a) - set(b)), sorted(set(b) - set(a))))

        # 3. 润色
        payload = {"target_role": ROLE, "summary": EXTRACT["summary"],
                   "experiences": EXTRACT["experience_context"],
                   "skills": "、".join(SKILLS), "selected": [], "deep_layout": True,
                   "model_mode": "local"}
        r = timed("润色", lambda: client.post("/api/resume-polish", json=payload))
        ok("润色 200", r.status_code == 200, "%s %s" % (r.status_code, r.text[:200]))
        polished = (r.json().get("polished") or {}) if r.status_code == 200 else {}
        ok("润色保留全部经历条目", len(polished.get("experiences") or []) == 1, str(polished)[:200])

        # 4. 导出 DOCX（临时模板，结束即删）
        store.save_docx({"id": TEMPLATE_ID, "name": "全流程临时模板", "enabled": True}, raw_template)
        try:
            export_payload = {"template_id": TEMPLATE_ID, "name": "张三",
                              "contact": "13800000000", "target_role": ROLE,
                              "summary": EXTRACT["summary"],
                              "experiences": polished.get("experiences") or [],
                              "education": EXTRACT["education_detail"], "skills": "、".join(SKILLS)}
            r = timed("导出", lambda: client.post("/api/resume-export", json=export_payload))
            ok("导出 200 且返回 DOCX", r.status_code == 200 and
               r.content[:4] == b"PK\x03\x04", "%s %s" % (r.status_code, r.text[:120]))
        finally:
            store.delete(TEMPLATE_ID)

        # 5. 洞察 → 学习（同一批缺口流转）
        insight_payload = {"sample_text": "岗位样本里常提到 SQL 与 Python。",
                           "skills": SKILLS,
                           "career_context": "计算机专业应届生，目标后端开发。",
                           "target_role": ROLE, "materials": []}
        r = timed("洞察", lambda: client.post(
            "/api/llm", json={"task": "insight", "payload": insight_payload}))
        ok("洞察 200 且给出 3 条缺口", r.status_code == 200 and
           len(((r.json().get("data") or {}).get("focus") or [])) == 3,
           "%s %s" % (r.status_code, r.text[:200]))
        gaps = ((r.json().get("data") or {}).get("focus") or []) if r.status_code == 200 else []

        r = timed("学习", lambda: client.post("/api/llm", json={
            "task": "learning_path",
            "payload": {"gaps": gaps, "role": ROLE, "career_context": "后端方向", "materials": []}}))
        ok("学习 200 且给出技术栈", r.status_code == 200 and
           len(((r.json().get("data") or {}).get("stacks") or [])) >= 2,
           "%s %s" % (r.status_code, r.text[:200]))

        # 6. 面试：题目 → 反馈 → 报告（报告必须过事实闸门）
        ctx = timed("面试双路检索", lambda: client.post("/api/expert/context", json={
            "agent": "interview", "target_role": ROLE, "skills": SKILLS,
            "experience": PROJECT, "focus": PROJECT, "stage": "自我介绍",
            "gaps": gaps, "top_k": 4}))
        ok("面试检索 200 / 话术路非空 / 忽略补学缺口",
           ctx.status_code == 200 and
           len((ctx.json().get("talk_materials") or [])) > 0 and
           (ctx.json().get("gaps") or []) == [],
           "%s %s" % (ctx.status_code, str(ctx.json())[:200]))
        mats = (ctx.json().get("materials") or []) if ctx.status_code == 200 else []
        r = timed("面试出题", lambda: client.post("/api/llm", json={
            "task": "interview_question",
            "payload": {"stage": "自我介绍", "mode": "standard", "role": ROLE,
                        "project": PROJECT, "gaps": gaps, "materials": mats}}))
        ok("出题 200 且有题目", r.status_code == 200 and
           bool((r.json().get("data") or {}).get("question")), "%s" % r.status_code)
        r = timed("面试反馈", lambda: client.post("/api/llm", json={
            "task": "answer_feedback",
            "payload": {"question": "请讲项目", "answer": "我用 Python 完成接口与联调。",
                        "project": PROJECT, "mode": "standard", "gaps": gaps, "materials": mats}}))
        ok("反馈 200", r.status_code == 200 and
           bool((r.json().get("data") or {}).get("feedback")), "%s" % r.status_code)
        r = timed("面试报告", lambda: client.post("/api/llm", json={
            "task": "report",
            "payload": {"role": ROLE, "project": PROJECT, "turns": 1, "mode": "standard",
                        "gaps": gaps, "materials": mats}}))
        result_data = (r.json().get("data") or {}) if r.status_code == 200 else {}
        report = result_data.get("report") or result_data
        ok("报告 200 并记录事实闸门", r.status_code == 200 and
           isinstance(report.get("fact_check"), dict), "%s %s" % (r.status_code, str(report)[:200]))
        blob = " ".join(report.get("anchors") or []) + " ".join(report.get("advice") or [])
        ok("零数字输入不产出数字", not any(ch.isdigit() for ch in blob), blob[:200])

    total = round(time.perf_counter() - total_start, 3)
    ok("全流程 mock 耗时在基线内", total < SLO_TOTAL, "%.2fs" % total)
    print("耗时：", json.dumps(TIMINGS, ensure_ascii=False), "total=%.2fs" % total)
    print("\n%d PASS / %d FAIL" % (PASS, FAIL))

    # 真实模型 smoke：仅当本地模型可达时实测首次润色，不可达如实跳过（不算 FAIL）。
    base = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    import urllib.request
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=2):
            print("SMOKE 本地模型可达；真实耗时硬断言见 tests/real_slo_test.py"
                  "（run_all.py --only perf），本 mock 用例不做性能验收。")
    except Exception:
        print("SMOKE SKIP 本地模型不可达；真实 SLO 用例会显式 SKIP，不在此重复探测。")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
