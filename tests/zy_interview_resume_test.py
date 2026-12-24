#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面试断点续跑端到端测试：thread_id 透传、检查点脱敏、进度查询。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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


def main():
    from routers.common import LLMRequest
    req = LLMRequest(task="interview_question", payload={"stage": "自我介绍"},
                     thread_id="iv-test-001")
    ok("请求模型接受 thread_id", req.thread_id == "iv-test-001")
    try:
        LLMRequest(task="report", payload={}, thread_id="x" * 81)
        too_long = False
    except Exception:
        too_long = True
    ok("thread_id 长度受限", too_long)

    import agents.dispatch as dispatch
    import agents.interview_graph as iv

    # 1. dispatch 透传 thread_id 到三个面试入口
    seen = []
    orig_q, orig_f, orig_r = iv.run_question, iv.run_feedback, iv.run_report
    iv.run_question = lambda *a, **kw: (seen.append(("question", kw.get("thread_id"))), {"ok": True})[1]
    iv.run_feedback = lambda *a, **kw: (seen.append(("feedback", kw.get("thread_id"))), {"ok": True})[1]
    iv.run_report = lambda *a, **kw: (seen.append(("report", kw.get("thread_id"))), {"ok": True})[1]
    try:
        dispatch.run("interview_question", {"stage": "自我介绍"}, thread_id="tid-dispatch")
        dispatch.run("answer_feedback", {"question": "q", "answer": "a"}, thread_id="tid-dispatch")
        dispatch.run("report", {"role": "后端"}, thread_id="tid-dispatch")
    finally:
        iv.run_question, iv.run_feedback, iv.run_report = orig_q, orig_f, orig_r
    ok("dispatch 透传 thread_id 到面试三入口",
       all(t == "tid-dispatch" for _, t in seen) and [k for k, _ in seen] == [
           "question", "feedback", "report"], str(seen))

    # 2. 同一 thread_id 连续跑出题→反馈→报告，检查点只留阶段/计数、不留原文
    secret_answer = "我做了订单分析看板并用SQL汇总了唯一标记XYZ789"
    tid = "iv-resume-test-001"
    orig_sc = iv.structured_call
    iv.structured_call = lambda task, sp, ins, payload, connection=None: {
        "ok": True,
        "data": ({"question": "请介绍你的项目"} if task == "interview_question"
                 else {"feedback": "回答结构清楚", "tip": "补充结果"}
                 if task == "answer_feedback"
                 else {"advice": ["继续补充可核对结果"], "anchors": ["补充一项可核对的量化结果"]}),
        "model": "test", "provider": "server"}
    stub = [{"title": "单元测试岗位材料", "text": "数据分析岗位，负责订单数据汇总与看板。",
             "source": "builtin", "grade": "D"}]
    try:
        r1 = iv.run_question("数据分析", stage=0, job_materials=stub, talk_materials=stub,
                             project="订单分析看板", thread_id=tid)
        r2 = iv.run_feedback("请介绍你的项目", secret_answer, materials=stub,
                             project="订单分析看板", thread_id=tid)
        r3 = iv.run_report("数据分析", qa=[{"q": "请介绍你的项目", "a": secret_answer}],
                           materials=stub, project="订单分析看板", turns=1, thread_id=tid)
    finally:
        iv.structured_call = orig_sc

    ok("三次调用复用同一 thread_id",
       r1.get("thread_id") == r2.get("thread_id") == r3.get("thread_id") == tid,
       str((r1.get("thread_id"), r2.get("thread_id"), r3.get("thread_id"))))
    ok("出题新建 / 后续续跑标记正确",
       r1.get("resumed") is False and r2.get("resumed") is True and r3.get("resumed") is True,
       str((r1.get("resumed"), r2.get("resumed"), r3.get("resumed"))))

    state = iv.resume_state(tid)
    ok("进度查询返回阶段与计数", state.get("ok") is True and state.get("resumable") is True
       and state.get("task") == "report" and state.get("raw_text_persisted") is False, str(state))
    ok("进度查询不回显回答原文", "XYZ789" not in str(state) and secret_answer not in str(state))

    # 直接扫描 InMemorySaver 的全部序列化内容，确认原文未进检查点
    saver = iv._checkpointer()
    blob_text = repr(getattr(saver, "storage", {})) + repr(getattr(saver, "blobs", {}))
    ok("检查点 blobs 不含回答原文", "XYZ789" not in blob_text and secret_answer not in blob_text)

    missing = iv.resume_state("iv-not-exist-999")
    ok("未知 thread_id 明确返回未找到", missing.get("ok") is False
       and missing.get("error") == "THREAD_NOT_FOUND", str(missing))
    empty = iv.resume_state("")
    ok("空 thread_id 明确拒绝", empty.get("error") == "THREAD_ID_REQUIRED", str(empty))

    # 3. 路由入口不回显原文
    from routers.expert import interview_resume
    route = interview_resume({"thread_id": tid})
    ok("resume 路由只回元信息", route.get("ok") is True and "XYZ789" not in str(route))

    print("%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
