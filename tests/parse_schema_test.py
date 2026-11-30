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
    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
