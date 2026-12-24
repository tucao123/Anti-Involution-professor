#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专家 Agent 图单元测试（不依赖真实 LLM / 服务，纯本地断言）。

覆盖方案验收点：
- 三张图可构建、节点齐全、无现代依赖时降级
- 状态字段完整（尤其 interview 的 answer/gaps 不被 LangGraph 丢弃）
- 缺口边界：gaps 只在反馈/报告对照，出题与双索引不接补学清单
- 合规：C 级原文闸门、审计、checkpointer 不存原文
- dispatch 按 task 分发、异常降级 legacy
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 本地断言不依赖检索库：带一份最小岗位材料，跳过 retrieve_dual 的在线补检索
STUB_MATERIALS = [{"title": "单元测试岗位材料", "text": "数据分析岗位，负责订单数据汇总与看板。",
                   "source": "builtin", "grade": "D"}]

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
    ok("状态含四图", st.get("graphs") == ["insight", "coach", "learning_path", "interview"], str(st))

    # 图结构
    from agents.insight_graph import build_graph as ig
    from agents.coach_graph import build_graph as cg
    from agents.learning_graph import build_graph as lgf
    from agents.interview_graph import build_graph as vg
    ok("洞察图节点", set(ig().nodes) >= {"extract_fields", "retrieve", "generate", "validate"})
    ok("辅导图节点", set(cg().nodes) >= {"intent", "retrieve", "decide", "answer", "validate"})
    ok("定向学习图节点", set(lgf().nodes) >= {"retrieve", "generate", "validate"})
    ok("面试图节点", set(vg("question").nodes) >= {"load_gaps", "retrieve_dual", "generate", "validate"})

    # 状态字段完整性（LangGraph 只保留声明字段，曾因 answer 未声明导致丢失）
    from agents.state import InterviewState
    for f in ("role", "mode", "stage", "gaps", "job_materials", "talk_materials",
              "qa", "answer", "last_answer", "question", "report", "feedback"):
        ok("状态字段 %s" % f, f in InterviewState.__annotations__)
    from agents.state import LearningState
    for f in ("gaps", "role", "career_context", "parsed_profile", "skills", "pace", "materials"):
        ok("学习状态字段 %s" % f, f in LearningState.__annotations__)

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

    # 双索引：出题检索不接补学缺口（用 mock 避免真实检索）
    import agents.interview_graph as iv
    import agents.tools as atools
    orig = atools.retrieve_interview
    captured = {}

    def fake_invoke(args):
        captured["args"] = args
        return {"ok": True, "job_materials": [],
                "talk_materials": [{"kind": "interview_talk", "title": "追问", "text": "证据"}]}

    class FakeTool:
        invoke = staticmethod(fake_invoke)
    atools.retrieve_interview = FakeTool()
    iv._retrieve_dual({"role": "ai", "mode": "pressure", "gaps": ["SQL分组"],
                       "stage_name": "压力面", "trace": []})
    ok("出题检索不吃补学缺口", "gaps_json" not in captured.get("args", {}), str(captured))
    ok("检索保留话术路隔离", "talk" not in captured.get("args", {}), str(captured))
    ok("出题检索带当前 mode 与严格话术",
       captured.get("args", {}).get("mode") == "pressure" and
       captured.get("args", {}).get("strict_talk") is True,
       str(captured.get("args")))
    # 检索不到话术时必须报错，不能用空素材硬生成
    def empty_invoke(args):
        return {"ok": True, "job_materials": [], "talk_materials": []}
    atools.retrieve_interview = type("EmptyTool", (), {"invoke": staticmethod(empty_invoke)})()
    _err = iv._retrieve_dual({"role": "ai", "mode": "pressure", "stage_name": "压力面", "trace": []})
    ok("话术检索为空时明确失败", _err.get("error") == "TALK_RETRIEVAL_EMPTY", str(_err))
    atools.retrieve_interview = orig

    # 出题入口：即使旧调用传了 gaps，也不得进入出题 payload / hints
    orig_q_sc = iv.structured_call

    def spy_question(task, system_prompt, instruction, payload, connection=None):
        captured["q_gaps"] = payload.get("gaps")
        captured["q_hints"] = payload.get("_hints") or ""
        return {"ok": True, "data": {"question": "讲讲你做过的项目"},
                "model": "test", "provider": "server"}

    iv.structured_call = spy_question
    iv.run_question("数据分析", stage=1, gaps=["SQL分组"], project="做过订单分析看板",
                    job_materials=[{"kind": "job_info", "title": "岗位", "text": "证据"}],
                    talk_materials=[{"kind": "interview_talk", "title": "追问", "text": "证据"}])
    iv.structured_call = orig_q_sc
    ok("出题 payload 不带补学缺口", captured.get("q_gaps") == [], str(captured.get("q_gaps")))
    ok("出题提示不强制覆盖缺口", "补学缺口" not in captured.get("q_hints", ""),
       str(captured.get("q_hints")))

    # 答案传递（回归 bug）：正常路径走 structured_call，mock 它验证 answer 进 payload
    orig_sc = iv.structured_call

    def spy(task, system_prompt, instruction, payload, connection=None):
        captured["answer"] = payload.get("answer")
        return {"ok": True, "data": {"feedback": "ok", "tip": "ok"},
                "model": "test", "provider": "server"}

    iv.structured_call = spy
    iv.run_feedback("问题", "我的真实回答", gaps=["SQL"], job_materials=STUB_MATERIALS)
    ok("answer 正确进状态", captured.get("answer") == "我的真实回答", str(captured.get("answer")))
    iv.structured_call = orig_sc

    # 报告红线（P0-1 修正）：原文零数字，只剥编造的数值 / 参数 / 专名，保留句子有用部分。
    hallucinated = {
        "advice": ["设计支持500+班级并发签到的RESTful接口，MySQL查询平均耗时<180ms（JMeter 300并发压测）"],
        "anchors": ["chunk_size=256, overlap=64，P95延迟<320ms，89.7%的top-3相关片段召回率"],
    }
    orig_iv_sc = iv.structured_call
    iv.structured_call = lambda task, system_prompt, instruction, payload, connection=None: {
        "ok": True, "data": dict(hallucinated), "model": "test", "provider": "server"}
    guarded = iv.run_report("后端开发", job_materials=STUB_MATERIALS,
                            project="课程签到系统：使用Express和MySQL开发后端接口，负责数据表设计")
    report = guarded.get("data") or {}
    blob = " ".join(report.get("anchors") or []) + " " + " ".join(report.get("advice") or [])
    ok("零数字简历报告不编造数字", not re.search(r"\d+", blob), blob[:200])
    check = report.get("fact_check") or {}
    ok("报告附 fact_check 拦截记录",
       check.get("mode") == "guarded" and len(check.get("blocked") or []) >= 2, str(check)[:200])
    repaired_lines = (report.get("advice") or []) + (report.get("anchors") or [])
    ok("局部修复保留句子骨架而不是整条丢弃",
       any("并发签到" in x and "耗时" in x for x in repaired_lines) and
       any("召回率" in x for x in repaired_lines) and
       len(set(repaired_lines)) == len(repaired_lines), str(repaired_lines)[:240])
    ok("fact_check 记录修复前后文本",
       len(check.get("repaired") or []) >= 2 and
       all(x.get("from") and x.get("to") for x in check["repaired"]), str(check)[:240])

    # 原文真有的数字照常保留，不误伤。
    real = {"advice": ["把500个班级并发签到的耗时优化到180ms以内"],
            "anchors": ["保持查询平均耗时180ms的稳定表现"]}
    iv.structured_call = lambda task, system_prompt, instruction, payload, connection=None: {
        "ok": True, "data": dict(real), "model": "test", "provider": "server"}
    kept = iv.run_report("后端开发", job_materials=STUB_MATERIALS,
                         project="设计支持500个班级并发签到，查询平均耗时180ms")
    report2 = kept.get("data") or {}
    blob2 = " ".join(report2.get("anchors") or []) + " " + " ".join(report2.get("advice") or [])
    ok("原文真实数字保留",
       "500" in blob2 and "180" in blob2 and
       (report2.get("fact_check") or {}).get("mode") == "inferred", blob2[:200])
    iv.structured_call = orig_iv_sc

    # 定向学习：岗位背景 / 证据 / 缺口进入生成 payload，不夹带画像身份与冗余长文本（mock 避免真实模型调用）
    import agents.learning_graph as lg
    orig_lg_sc = lg.structured_call

    def spy_lp(task, system_prompt, instruction, payload, connection=None):
        captured["lp_task"] = task
        captured["lp_payload"] = payload
        captured["lp_prompt_ok"] = ("严禁输出链接" in system_prompt
                                    and "依据用户填写的项目经历与目标岗位综合判断" in system_prompt
                                    and "并行" in system_prompt)
        return {"ok": True, "provider": "qwen", "credential_scope": "server", "model": "test",
                "data": {"role": "数据分析实习生", "note": "岗位样本常提到Python整理与SQL汇总。",
                         "stacks": [{"name": "Python（基础）", "why": "岗位样本常提到用Python整理数据。", "step": 1},
                                    {"name": "SQL", "why": "岗位样本常提到按维度汇总数据。", "step": 1}]}}

    lg.structured_call = spy_lp
    lp = lg.run(gaps=["本周写 3 条 SQL 分组"], role="数据分析实习生", career_context="技能方向：Python",
                materials=[{"source_id": "job-1", "title": "样本1", "text": "要求SQL汇总"}])
    ok("学习任务名正确", captured.get("lp_task") == "learning_path", str(captured.get("lp_task")))
    ok("学习带岗位背景", captured.get("lp_payload", {}).get("career_context") == "技能方向：Python")
    ok("学习带岗位证据", len(captured.get("lp_payload", {}).get("materials") or []) == 1)
    ok("学习禁课程与链接", captured.get("lp_prompt_ok") is True)
    ok("学习缺口归一化为技术栈", captured["lp_payload"]["gaps"] == ["SQL 分组"],
       str(captured["lp_payload"]["gaps"]))
    ok("学习不收画像身份与冗余长文本",
       not {"sub", "pace", "parsed_profile", "calibration"} & set(captured["lp_payload"]),
       str(list(captured["lp_payload"])))

    # 内容质量：结构、why、链接只来自固定字典
    ok("学习结果结构完整", lp.get("validated") is True and len(lp["data"]["stacks"]) == 2)
    stacks = lp["data"]["stacks"]
    ok("技术栈名归一化后查到链接", stacks[0]["link"] == "https://docs.python.org/zh-cn/3/",
       str(stacks[0]))
    ok("固定字典给出 SQL 文档", stacks[1]["link"] == "https://www.postgresql.org/docs/current/",
       str(stacks[1]))
    ok("why 有内容且无 URL", all(len(s["why"]) >= 8 and "http" not in s["why"] for s in stacks))
    ok("同 step 标记为并行分支", [s["step"] for s in stacks] == [1, 1],
       str([s["step"] for s in stacks]))
    ok("学习图只有三节点", lg.status()["nodes"] == ["retrieve", "generate", "validate"],
       str(lg.status()))

    # 增强：练法 / 自测字段、无来源分类标签、违禁词丢弃
    ok("旧输出缺省练法字段也能过校验",
       all(s.get("how") == "" and s.get("check") == "" for s in stacks), str(stacks))
    ok("技术栈不输出来源分类标签", all("basis" not in s for s in stacks), str(stacks))

    def spy_practice(task, system_prompt, instruction, payload, connection=None):
        return {"ok": True, "provider": "qwen", "credential_scope": "server", "model": "test",
                "data": {"role": "后端开发", "note": "依据你填写的项目经历与目标岗位综合判断。",
                         "stacks": [
                             {"name": "Git", "why": "岗位样本常提到版本管理。", "step": 1,
                              "how": "在本地仓库提交一次改动并查看历史。", "check": "能否说清 commit 与 branch 的区别？"},
                             {"name": "SQL", "why": "分组汇总是用例。", "step": 2,
                              "how": "第 3 周看完某机构课程。", "check": "报名一门 ¥999 认证课。"},
                         ]}}

    lg.structured_call = spy_practice
    practice = lg.run(gaps=["Git 分支管理"], role="后端开发", materials=[])
    lg.structured_call = orig_lg_sc
    ps = practice["data"]["stacks"]
    ok("练法与自测保留", ps[0]["how"] and ps[0]["check"], str(ps[0]))
    ok("模型乱标的来源字段被丢弃", all("basis" not in s for s in ps), str(ps))
    ok("违禁周期/价格的练法与自测被丢弃", not ps[1]["how"] and not ps[1]["check"], str(ps[1]))

    import learning_links as _ll
    ok("链接白名单扩充命中 Kafka",
       _ll.link_for("Kafka").startswith("https://kafka.apache.org/"), _ll.link_for("Kafka"))

    # step 倒退会被修正为不倒退；旧输出（无 step）按一项一步兼容
    def spy_step(task, system_prompt, instruction, payload, connection=None):
        return {"ok": True, "provider": "qwen", "credential_scope": "server", "model": "test",
                "data": {"role": "数据分析实习生", "note": "依据你填写的项目经历与目标岗位综合判断。",
                         "stacks": [{"name": "Python", "why": "岗位样本常提到用Python整理数据。", "step": 3},
                                    {"name": "SQL", "why": "岗位样本常提到按维度汇总数据。", "step": 1},
                                    {"name": "pandas", "why": "岗位样本常提到做数据整理。", "step": 2}]}}

    lg.structured_call = spy_step
    stepped = lg.run(gaps=["SQL分组"], role="数据分析实习生", materials=[])
    lg.structured_call = orig_lg_sc
    ok("step 倒退被修正且并行保留",
       [s["step"] for s in stepped["data"]["stacks"]] == [3, 3, 3],
       str([s["step"] for s in stepped["data"]["stacks"]]))

    # dispatch 降级：强制 legacy 模式（mock 掉降级生成器，本测试设计上不依赖真实 LLM）
    from agents import dispatch
    orig_fw = dispatch.framework
    orig_legacy = dispatch.legacy_generate
    dispatch.framework = lambda: "legacy"
    dispatch.legacy_generate = lambda *a, **k: {
        "ok": True, "data": {"stub": True}, "framework": "legacy",
    }
    try:
        r = dispatch.run("insight", {"sample_text": "SQL", "skills": [], "target_role": "x"})
        ok("legacy 模式可运行", r.get("data") is not None and r.get("framework") == "legacy", str(r)[:200])
    finally:
        dispatch.legacy_generate = orig_legacy
        dispatch.framework = orig_fw

    # dispatch 把 /api/llm 的 learning_path 映射到新图
    orig_lg_run = lg.run

    def spy_run(**kwargs):
        captured["dispatch_lp"] = kwargs
        return {"ok": True, "data": {"stacks": []}, "framework": "langgraph"}

    lg.run = spy_run
    dispatch.run("learning_path", {"gaps": ["SQL分组"], "role": "数据分析实习生"}, sub="test-sub")
    ok("dispatch 学习映射", captured.get("dispatch_lp", {}).get("role") == "数据分析实习生")
    ok("dispatch 学习不传画像身份", "sub" not in captured.get("dispatch_lp", {}),
       str(captured.get("dispatch_lp")))
    lg.run = orig_lg_run

    # 无材料时如实说明缺证据并标注综合判断；岗位编号与模型编造 URL 一律清掉；未命中字典留空链接
    from agents.learning_graph import _NO_EVIDENCE_NOTE

    def spy_code(task, system_prompt, instruction, payload, connection=None):
        return {"ok": True, "provider": "qwen", "credential_scope": "server", "model": "test",
                "data": {"role": "数据分析实习生",
                         "note": "样本 J10378 与 J98221 都要求SQL汇总。https://bad.example.com/course",
                         "stacks": [{"name": "SQL", "why": "样本 J10378 要求按维度汇总 https://bad.example.com"},
                                    {"name": "Python", "why": "岗位样本常提到用Python整理数据"},
                                    {"name": "看板搭建", "why": "岗位样本常提到做可视化看板"}]}}

    # 固定现场检索为空，避免本地检索库状态影响「无材料」断言
    orig_rj = atools.retrieve_job

    class EmptyTool:
        invoke = staticmethod(lambda args: {"materials": []})

    atools.retrieve_job = EmptyTool()
    lg.structured_call = spy_code
    coded = lg.run(gaps=["SQL分组"], role="数据分析实习生", materials=[])
    lg.structured_call = orig_lg_sc
    atools.retrieve_job = orig_rj
    cs = coded["data"]["stacks"]
    ok("无材料时如实标注综合判断", _NO_EVIDENCE_NOTE in coded["data"]["note"],
       coded["data"]["note"][:100])
    ok("岗位编号已脱敏", "J10378" not in coded["data"]["note"] and "J10378" not in cs[0]["why"],
       coded["data"]["note"][:80])
    ok("模型编造 URL 被剔除",
       "http" not in coded["data"]["note"] and all("http" not in s["why"] for s in cs),
       coded["data"]["note"][:80])
    ok("未命中字典留空链接", cs[2]["link"] == "", str(cs[2]))
    ok("旧输出无 step 时按一项一步", [s["step"] for s in cs] == [1, 2, 3],
       str([s["step"] for s in cs]))

    # 画像层保留（洞察 / 面试 / 反馈仍回流）；学习链路本身不读写画像
    import user_profile as up
    test_sub = "graph-test-sub"
    up.clear(test_sub)
    up.update_from_plan(test_sub, {"paths": [{"skill": "SQL分组", "priority": "high",
                                             "depends_on": 0, "stages": [{"week": 1}]}]}, 6)
    up.update_from_interview(test_sub, feedback="回答缺少可核对证据", skill="SQL分组")
    pv = up.public_view(test_sub)["profile"]
    ok("画像写入计划摘要", len(pv["learning"]["plan"]) == 1)
    ok("画像写入面试掌握度", pv["mastery"]["SQL分组"]["level"] == "weak",
       str(pv["mastery"].get("SQL分组")))
    up.clear(test_sub)
    ok("画像可清除", up.public_view(test_sub)["profile"]["learning"]["plan"] == [])

    # ---- 面试四维量化评分与四题汇总（新增契约） ----
    import llm as _llm
    dims = tuple(_llm.INTERVIEW_DIMENSIONS)
    ok("四维评分维度固定", dims == ("结构逻辑", "证据支撑", "岗位匹配", "表达清晰"), str(dims))

    orig_sc = iv.structured_call
    iv.structured_call = lambda task, sp, ins, payload, connection=None: {
        "ok": True, "data": {"feedback": "具体反馈", "tip": "下一步动作"},
        "model": "test", "provider": "server"}
    fb = iv.run_feedback("讲讲你的项目",
                         "我做了数据分析，用 SQL 汇总了订单并产出看板，先梳理需求再落地。",
                         gaps=["SQL"], job_materials=STUB_MATERIALS)
    iv.structured_call = orig_sc
    fdata = fb.get("data") or {}
    fscores = fdata.get("scores") or []
    ok("模型未给分也补齐四维", len(fscores) == 4 and
       [x.get("dimension") for x in fscores] == list(dims), str(fscores))
    ok("本地补分标注来源", fdata.get("score_source") == "local", str(fdata.get("score_source")))
    ok("分数在 1–5 且附依据",
       all(1 <= int(x["score"]) <= 5 and len(str(x.get("why") or "")) >= 2 for x in fscores),
       str(fscores))

    model_scores = [{"dimension": d, "score": 4, "why": "模型给分依据"} for d in dims]
    iv.structured_call = lambda task, sp, ins, payload, connection=None: {
        "ok": True, "data": {"feedback": "具体反馈", "tip": "下一步动作",
                             "scores": model_scores, "score_source": "model"},
        "model": "test", "provider": "server"}
    fb2 = iv.run_feedback("讲讲你的项目", "我做了数据分析，用 SQL 汇总订单并产出看板。",
                          job_materials=STUB_MATERIALS)
    iv.structured_call = orig_sc
    ok("模型给分优先不被覆盖",
       all(x["score"] == 4 for x in ((fb2.get("data") or {}).get("scores") or [])) and
       (fb2.get("data") or {}).get("score_source") == "model", str(fb2.get("data")))

    qa = []
    for i in range(4):
        qa.append({"q": "第%d题" % (i + 1), "a": "我的回答%d" % i,
                   "score_source": "model",
                   "scores": [{"dimension": d, "score": v, "why": "依据"}
                              for d, v in zip(dims, (4, 3, 3, 1))]})
    ok("四题汇总算总分与最低维度",
       iv.summarize_scores(qa)["overall"] == 2.75 and
       iv.summarize_scores(qa)["weakest"] == "表达清晰" and
       iv.summarize_scores(qa)["turns"] == 4, str(iv.summarize_scores(qa)))

    local_qa = [dict(x, score_source="local") for x in qa]
    lsum = iv.summarize_scores(local_qa)
    ok("本地规则分不进汇总",
       lsum["turns"] == 0 and lsum["overall"] == 0 and lsum["source"] == "local", str(lsum))

    import llm
    fb_prompt = llm.TASKS["answer_feedback"]
    ok("四维提示词含逐档评分锚点",
       all(k in fb_prompt for k in ("结构逻辑：5=", "证据支撑：5=", "岗位匹配：5=",
                                   "表达清晰：5=", "2 分和 4 分取相邻两档之间")),
       "answer_feedback 提示词缺少逐档锚点")

    q_prompt = llm.TASK_SYSTEM_PROMPTS["interview_question"] + llm.TASKS["interview_question"]
    ok("出题提示词不强制从缺口发问",
       "必须从 gaps" not in q_prompt and "为了覆盖补学清单而人为造题" in q_prompt,
       "interview_question 提示词仍保留缺口必问规则")
    ok("状态描述不再承诺缺口出题",
       "从 gaps 挑项" not in iv.status().get("gap_link", ""),
       str(iv.status().get("gap_link")))

    iv.structured_call = lambda task, sp, ins, payload, connection=None: {
        "ok": True, "data": {"advice": ["对应最低维度补一条证据"], "anchors": ["补一项可核对结果"]},
        "model": "test", "provider": "server"}
    report = iv.run_report("数据分析师", qa=qa, job_materials=STUB_MATERIALS)
    iv.structured_call = orig_sc
    summary = (report.get("data") or {}).get("score_summary") or {}
    ok("报告响应带服务端汇总", summary.get("turns") == 4 and len(summary.get("dimensions") or []) == 4,
       str(summary))

    # 反馈 / 报告补检索必须带环节词：空 stage 的话术 query 会把召回带向 job_info，
    # material_kind 过滤后话术路为 0，strict_talk 下直接 TALK_RETRIEVAL_EMPTY（502）。
    orig_run = iv._run
    captured_states = []

    def spy_run(kind, state, connection=None, thread_id=None, project=""):
        captured_states.append((kind, state))
        return {"ok": True, "data": {}, "framework": "langgraph"}

    iv._run = spy_run
    try:
        iv.run_feedback("讲讲项目", "我用SQL做了分析", materials=STUB_MATERIALS)
        iv.run_report("数据分析师", qa=[], materials=STUB_MATERIALS)
        iv.run_feedback("讲讲项目", "我用SQL做了分析", stage_name="压力面", materials=STUB_MATERIALS)
    finally:
        iv._run = orig_run
    fb_state = captured_states[0][1]
    rp_state = captured_states[1][1]
    fb_explicit = captured_states[2][1]
    ok("反馈补检索带默认环节词", fb_state.get("stage_name") == "自我介绍",
       str(fb_state.get("stage_name")))
    ok("报告补检索带默认环节词", rp_state.get("stage_name") == "自我介绍",
       str(rp_state.get("stage_name")))
    ok("反馈显式环节词不被覆盖", fb_explicit.get("stage_name") == "压力面",
       str(fb_explicit.get("stage_name")))

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
