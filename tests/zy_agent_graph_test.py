#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专家 Agent 图单元测试（不依赖真实 LLM / 服务，纯本地断言）。

覆盖方案验收点：
- 三张图可构建、节点齐全、无现代依赖时降级
- 状态字段完整（尤其 interview 的 answer/gaps 不被 LangGraph 丢弃）
- 缺口联动：gaps 进状态、双索引隔离、答案正确传递
- 合规：C 级原文闸门、审计、checkpointer 不存原文
- dispatch 按 task 分发、异常降级 legacy
"""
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
    # 依赖检测
    import agents
    ok("langgraph 可用", agents.available())
    ok("默认框架 langgraph", agents.framework() in ("langgraph", "legacy"))
    st = agents.status()
    ok("状态含三图", st.get("graphs") == ["insight", "coach", "interview"], str(st))

    # 图结构
    from agents.insight_graph import build_graph as ig
    from agents.coach_graph import build_graph as cg
    from agents.interview_graph import build_graph as vg
    ok("洞察图节点", set(ig().nodes) >= {"extract_fields", "retrieve", "generate", "validate"})
    ok("辅导图节点", set(cg().nodes) >= {"intent", "retrieve", "decide", "answer", "validate"})
    ok("面试图节点", set(vg("question").nodes) >= {"load_gaps", "retrieve_dual", "generate", "validate"})

    # 状态字段完整性（LangGraph 只保留声明字段，曾因 answer 未声明导致丢失）
    from agents.state import InterviewState
    for f in ("role", "mode", "stage", "gaps", "job_materials", "talk_materials",
              "qa", "answer", "last_answer", "question", "report", "feedback"):
        ok("状态字段 %s" % f, f in InterviewState.__annotations__)

    # 合规工具
    from agents.tools import TOOLS, check_outbound
    ok("工具齐全", {t.name for t in TOOLS} >= {
        "retrieve_job", "retrieve_interview", "check_outbound", "validate_structured", "audit_event"})
    safe = check_outbound.invoke({"payload_json": '{"target_role":"数据分析"}'})
    ok("外发闸门放行普通字段", safe.get("safe") is True, str(safe))
    blocked = check_outbound.invoke({"payload_json": '{"jd_text":"用户原文简历"}'})
    ok("外发闸门拦截 C 级原文", blocked.get("safe") is False and blocked.get("code") == "USER_DATA_BLOCKED", str(blocked))

    # 缺口状态进度（不调 LLM，直接验节点）
    from agents.interview_graph import _load_gaps
    g = _load_gaps({"gaps": ["SQL分组", "  ", "Python清洗", "x" * 100]})
    ok("gaps 清洗与截断",
       g["gaps"][0] == "SQL分组" and g["gaps"][1] == "Python清洗" and len(g["gaps"][2]) == 80,
       str(g)[:200])

    # 双索引：gaps 只进岗位路（用 mock 避免真实检索）
    import agents.interview_graph as iv
    import agents.tools as atools
    orig = atools.retrieve_interview
    captured = {}

    def fake_invoke(args):
        captured["gaps_json"] = args.get("gaps_json")
        captured["has_talk"] = "talk" in args
        return {"job_materials": [], "talk_materials": []}

    class FakeTool:
        invoke = staticmethod(fake_invoke)
    atools.retrieve_interview = FakeTool()
    iv._retrieve_dual({"role": "ai", "gaps": ["SQL分组"], "stage_name": "压力面", "trace": []})
    ok("检索传 gaps", "SQL分组" in (captured.get("gaps_json") or ""), str(captured))
    ok("话术路不吃 gaps", captured.get("has_talk") is False, str(captured))
    atools.retrieve_interview = orig

    # 答案传递（回归 bug）：正常路径走 structured_call，mock 它验证 answer 进 payload
    orig_sc = iv.structured_call

    def spy(task, system_prompt, instruction, payload, connection=None):
        captured["answer"] = payload.get("answer")
        return {"ok": True, "data": {"feedback": "ok", "tip": "ok"},
                "model": "test", "provider": "server"}

    iv.structured_call = spy
    iv.run_feedback("问题", "我的真实回答", gaps=["SQL"])
    ok("answer 正确进状态", captured.get("answer") == "我的真实回答", str(captured.get("answer")))
    iv.structured_call = orig_sc

    # dispatch 降级：强制 legacy 模式
    from agents import dispatch
    orig_fw = dispatch.framework
    dispatch.framework = lambda: "legacy"
    r = dispatch.run("insight", {"sample_text": "SQL", "skills": [], "target_role": "x"})
    ok("legacy 模式可运行", r.get("data") is not None and r.get("framework") == "legacy", str(r)[:200])
    dispatch.framework = orig_fw

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
