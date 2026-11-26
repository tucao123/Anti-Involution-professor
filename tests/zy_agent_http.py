#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 框架 HTTP 端到端：登录后经 /api/llm 调各任务，确认走图且输出结构正确。"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = "http://127.0.0.1:8848"
PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1; print("PASS", name)
    else:
        FAIL += 1; print("FAIL", name, "-", str(detail)[:200])


def post(path, body, cookie=""):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode()), r.headers.get("Set-Cookie", "")


def get(path, cookie=""):
    req = urllib.request.Request(BASE + path, headers={"Cookie": cookie} if cookie else {})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def main():
    # agents status
    st = get("/api/agents/status")
    ok("agents status 可用", st.get("ok") and st.get("framework") == "langgraph", st)

    # demo 登录
    auth, c1 = post("/api/auth/github/authorize", {})
    state = auth.get("state", "")
    _, c2 = post("/api/auth/github/demo/confirm", {"state": state}, c1.split(";")[0])
    cookie = c2.split(";")[0] or c1.split(";")[0]
    sess = get("/api/auth/session", cookie)
    ok("登录成功", sess.get("authenticated") or sess.get("logged_in") or bool(sess.get("user")), sess)

    cases = [
        ("insight", {"sample_text": "SQL：样本常提到", "skills": ["SQL"], "target_role": "数据分析实习生", "materials": []}, "reading"),
        ("coach", {"message": "我想补SQL", "career_context": "数据分析实习生", "intent": "补SQL", "history": [], "materials": []}, "answer"),
        ("learning_path", {"gaps": ["SQL分组统计"], "role": "数据分析实习生",
                           "career_context": "技能方向：Python", "pace": "每周 6 小时",
                           "materials": [{"title": "样本1", "text": "岗位要求按维度汇总数据并说明口径"}]}, "stacks"),
        ("interview_question", {"stage": "自我介绍", "mode": "standard", "role": "数据分析实习生", "gaps": [], "materials": []}, "question"),
        ("answer_feedback", {"question": "讲讲项目", "answer": "我做过数据分析项目用SQL", "mode": "standard", "gaps": [], "materials": []}, "feedback"),
        ("report", {"role": "数据分析实习生", "turns": 1, "gaps": [], "qa": [], "materials": []}, "advice"),
    ]
    for task, payload, key in cases:
        try:
            r, _ = post("/api/llm", {"task": task, "payload": payload}, cookie)
            ok("%s 成功" % task, r.get("ok") is True, r)
            ok("%s 走 langgraph" % task, r.get("framework") == "langgraph", r.get("framework"))
            ok("%s 有 %s" % (task, key), key in (r.get("data") or {}), r.get("data"))
            ok("%s validated" % task, r.get("validated") is True, r.get("validated"))
            trace = r.get("trace") or []
            ok("%s 走 langchain structured" % task,
               any("langchain structured" in str(x) for x in trace) and
               not any("legacy fallback" in str(x) for x in trace), trace)
        except Exception as exc:
            ok("%s HTTP" % task, False, exc)

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
