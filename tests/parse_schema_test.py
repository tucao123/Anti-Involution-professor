#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两个解析入口的 schema 一致性回归：历史入口不得再漂移。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import resume_llm  # noqa: E402
import resume_parse  # noqa: E402
import server  # noqa: E402

PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


DATA = {
    "name": "张三", "phone": "13800000000", "education": "本科",
    "education_detail": "某某大学 计算机科学与技术 本科",
    "project_context": ["项目A：用 Python 做接口"], "skills": ["Python"],
    "summary": "自我评价：擅长协作", "age": "", "politics": "",
}


def main() -> int:
    client = TestClient(server.app)
    text = "姓名：张三 手机号：13800000000 项目简介：项目A"
    fake = {"data": DATA, "model_mode": "local", "fallback_reason": "",
            "llm_status": {"api": {}}}
    with patch.object(resume_llm, "run", return_value=fake):
        a = client.post("/api/local-vlm/extract", json={"mode": "text", "text": text}).json()
        b = client.post("/api/resume/parse-text", json={"text": text}).json()

    ok("两入口返回字段完全一致", set(a) == set(b),
       "only_a=%s only_b=%s" % (sorted(set(a) - set(b)), sorted(set(b) - set(a))))
    for field in ("resume_identity", "resume_education", "resume_skills", "parse_warnings",
                  "job_profile"):
        ok("两入口都有 %s" % field, field in a and field in b)
    identity = b.get("resume_identity") or {}
    ok("身份字段回填到历史入口", identity.get("name") == "张三" and
       identity.get("phone") == "13800000000", str(identity)[:200])
    exp = ((b.get("job_profile") or {}).get("experience_context") or [])
    ok("experience_context 不含自我评价", not any("自我评价" in str(x) for x in exp), str(exp)[:200])

    # P1-4：解析会话 → 润色复用。个人概述 / 身份仍走浏览器，不进服务端会话。
    source = {**DATA, "target_role": "后端开发",
              "experience_context": ["实习：用 SQL 统计"],
              "project_context": ["项目A：用 Python 做接口"],
              "skills": ["Python", "SQL"]}
    captured: dict = {}

    def fake_extract(task, payload, **kwargs):
        return {"data": source, "model_mode": "local", "fallback_reason": "",
                "llm_status": {"api": {}}}

    with patch.object(resume_llm, "run", side_effect=fake_extract):
        parsed = client.post("/api/local-vlm/extract",
                             json={"mode": "text", "text": text}).json()
    sid = parsed.get("session_id") or ""
    base = resume_parse.get_polish_source(sid)
    ok("解析返回润色会话 ID 且内容可用", bool(sid) and bool(base), str(parsed.get("session_id")))
    ok("会话不含身份与个人概述", "summary" not in (base or {}) and
       "张三" not in str(base) and "13800000000" not in str(base), str(base)[:200])

    def fake_polish(task, payload, **kwargs):
        captured["payload"] = dict(payload)
        return {"data": {"polished": {"summary": "", "experiences": list(payload["experiences"]),
                                      "skills": payload["skills"]},
                         "diagnostics": []},
                "model_mode": "local", "fallback_reason": "", "llm_status": {"api": {}}}

    with patch.object(resume_llm, "run", side_effect=fake_polish):
        reused = client.post("/api/resume-polish", json={
            "session_id": sid, "summary": "", "experiences": [], "skills": ""})
    ok("不手改前端字段时服务端复用解析结构化字段",
       reused.status_code == 200 and
       captured.get("payload", {}).get("experiences") == (base or {}).get("experiences") and
       captured.get("payload", {}).get("skills") == (base or {}).get("skills"),
       "%s %s" % (reused.status_code, str(captured.get("payload"))[:200]))

    with patch.object(resume_llm, "run", side_effect=fake_polish):
        drift = client.post("/api/resume-polish", json={
            "session_id": sid, "summary": "", "experiences": [], "skills": "",
            "target_role": "算法工程师"})
    ok("会话字段漂移返回明确错误",
       drift.status_code == 409 and drift.json().get("error") == "POLISH_SESSION_MISMATCH",
       "%s %s" % (drift.status_code, drift.text[:160]))

    with patch.object(resume_llm, "run", side_effect=fake_polish):
        override = client.post("/api/resume-polish", json={
            "session_id": sid, "summary": "", "experiences": [], "skills": "",
            "target_role": "算法工程师", "session_overrides": ["target_role"]})
    ok("显式标记手改字段后允许覆盖",
       override.status_code == 200 and
       captured.get("payload", {}).get("target_role") == "算法工程师",
       "%s %s" % (override.status_code, str(captured.get("payload"))[:200]))

    with patch.object(resume_llm, "run", side_effect=fake_polish):
        expired = client.post("/api/resume-polish", json={
            "session_id": "no_such_session", "summary": "", "experiences": [], "skills": ""})
    ok("过期 / 未知会话明确提示重新解析",
       expired.status_code == 410 and expired.json().get("error") == "POLISH_SESSION_EXPIRED",
       "%s %s" % (expired.status_code, expired.text[:160]))
    resume_parse.delete(sid)

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
