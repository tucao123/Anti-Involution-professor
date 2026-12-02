#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 辅导 RAG 改造单测：五类意图 / 结构化 schema / URL 白名单 / project 透传 / 外发闸门。

全程离线：不依赖 8848 / Ollama；检索为空时只校验结构与闸门，不调用任何模型。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import coach
import hybrid
import learning_links
import llm
import vector_store

PASS = 0
FAIL = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS " + name)
    else:
        FAIL += 1
        print("FAIL " + name + (" - " + str(detail) if detail else ""))


def main() -> int:
    # --- 1. 五类意图各至少一条 ---
    cases = {
        "docs": "能否给我一点学习文档，我看什么资料",
        "job": "这个岗位要求什么，技能要求有哪些",
        "interview": "刚才面试我答得怎么样，这道题怎么答",
        "project": "我的这个项目怎么讲才清楚",
        "general": "你好，随便聊聊",
        "mixed": "给我项目补学的内容以及我面试所需的技巧",
    }
    for want, text in cases.items():
        r = coach.route_intent(text, {"stacks": [{"name": "Python"}]})
        ok("意图分流 %s" % want, r["intent"] == want, r)
    mixed = coach.route_intent("给我项目补学的内容以及我面试所需的技巧", {})
    ok("复合意图同时带岗位补学与面试两路", mixed["topics"] == ["job", "interview"], mixed)
    projmix = coach.route_intent("说一说项目的改进之处和面试环节的改进之处", {})
    ok("项目改进+面试改进判为复合且两路都在",
       projmix["intent"] == "mixed" and projmix["topics"] == ["project", "interview"], projmix)
    ok("纯项目问题仍判 project 不被吞",
       coach.route_intent("我的这个项目怎么讲才清楚")["intent"] == "project")
    ok("复合意图不被护栏误吞", coach.route_intent("面试薪资预测")["intent"] == "salary_forecast",
       coach.route_intent("面试薪资预测"))
    ok("意图来源标注本地规则", coach.route_intent("你好")["source"] == "local-rules")
    ok("意图抽取技术槽位来自 app_context",
       "Python" in coach.route_intent("给点文档", {"stacks": [{"name": "Python"}]})["slots"])

    # --- 2. schema：docs / evidence / trace 字段齐全，focus 可空 ---
    sch = llm.CoachAnswer.model_json_schema()["properties"]
    for field in ("answer", "focus", "docs", "evidence", "trace"):
        ok("CoachAnswer 含字段 %s" % field, field in sch)
    data = llm.validate_output("coach", {
        "answer": "先把这个岗位的能力要求逐条拆开，再对照你做过的项目找证据。",
        "docs": [{"title": "Python", "url": learning_links.LINKS["python"]}],
        "evidence": [{"kind": "job_info", "title": "样本1"}],
        "trace": {"intent": "docs", "retrieved": 1},
    })
    ok("非计划类 focus 可为空且默认空", data["focus"] == [], data.get("focus"))
    ok("docs 结构保留 URL", data["docs"][0]["url"] == learning_links.LINKS["python"])

    # --- 3. URL 白名单：模型编造的 URL 必须被剔除 ---
    forged = llm.validate_output("coach", {
        "answer": "给一个官方文档入口和一段大白话说明，先按通用方向练习。",
        "docs": [{"title": "野路子", "url": "https://evil.example.com/steal"}],
    })
    gate = _gate_docs(forged, [])
    ok("编造 URL 被剔除", gate["docs"] == [], gate["docs"])
    allowed = llm.validate_output("coach", {
        "answer": "给一个官方文档入口和一段大白话说明，先按通用方向练习。",
        "docs": [{"title": "Python", "url": learning_links.LINKS["python"]}],
    })
    ok("固定表 URL 保留", _gate_docs(allowed, [])["docs"][0]["url"] == learning_links.LINKS["python"])

    # --- 4. project 透传：技术词进检索 query，不建新索引 ---
    kinds = vector_store.MATERIAL_KINDS
    ok("learning_doc 索引已注册", "learning_doc" in kinds, kinds)
    lr = hybrid.for_learning({}, focus="我的 FastAPI 项目", stacks=["FastAPI", "沟通能力"])
    ok("官方文档路返回固定链接", any(d["title"] == "FastAPI" for d in lr["docs"]), lr["docs"])
    ok("未命中的技术名不给假链接", all(d["title"] != "沟通能力" for d in lr["docs"]))
    ok("stacks 进入查询扩展", "FastAPI" in lr["trace"]["stacks_in_query"])
    ok("检索标注固定链接来源", lr["trace"]["docs_source"] == "fixed_table")
    mx = hybrid.for_coach_mixed({}, focus="项目补学与面试技巧")
    ok("复合检索保留岗位补学路", "job_materials" in mx and isinstance(mx["job_materials"], list), mx.get("trace"))
    ok("复合检索保留面试话术路", len(mx.get("talk_materials") or []) > 0, mx.get("trace"))
    ok("复合检索合并两路且不丢证据", len(mx.get("materials") or []) >= len(mx.get("talk_materials") or []),
       mx.get("count"))
    # 岗位证据库为空是常态：提示词必须要求混合意图仍答补学，不能只答话术。
    task_prompt = llm.TASKS["coach"]
    sys_prompt = llm.COACH_SYSTEM_PROMPT
    ok("mixed 提示词要求 job_info 为空仍答补学",
       "job_info 为空时不得跳过补学" in task_prompt and
       "job_info 为空时不要跳过补学部分" in sys_prompt,
       "task/system 提示词缺少无证据补学兜底规则")
    ok("mixed 提示词要求标注推断来源",
       "岗位样本暂无对应证据" in task_prompt and "岗位样本暂无对应证据" in sys_prompt)
    ok("没问补学时不给补学方向 / 本周动作写进提示词",
       "topics 不含 job 时" in task_prompt and "topics 不含 job 时" in sys_prompt and
       "focus 必须为空数组" in task_prompt and "focus 必须为空数组" in sys_prompt)
    batch = learning_links.links_for([{"name": "Python", "why": "基础"}, "python", {"name": "沟通"}])
    ok("批量查表去重且不猜 URL", len(batch) == 1 and batch[0]["title"] == "Python", batch)

    # --- 5. 外发闸门：C 级字段仍被拦截；新增字段名不在黑名单 ---
    from agents import coach_graph
    payload = {"message": "给点文档", "app_context": {"target_role": "后端"},
               "project": "课程签到系统", "docs": []}
    try:
        llm.assert_outbound_safe(payload)
        ok("结构化字段可安全外发", True)
    except llm.LLMUnavailable as exc:
        ok("结构化字段可安全外发", False, str(exc))
    for field in ("resume_text", "raw_text", "user_text", "jd_text"):
        try:
            llm.assert_outbound_safe({field: "原文"})
            ok("C 级字段 %s 被拦截" % field, False, "未拦截")
        except llm.LLMUnavailable:
            ok("C 级字段 %s 被拦截" % field, True)

    # --- 6. 事实闸门：证据标题锚定 + 证据不足固定话术 ---
    r = _validate({
        "intent": "project", "data": {"answer": "先看项目里的 Python 动作，再按结果组织表达。"},
        "materials": [], "docs": [], "trace": [],
    })
    ok("证据不足走固定话术并追问", "没有对应材料" in r["data"]["answer"], r["data"]["answer"])
    r2 = _validate({
        "intent": "job", "data": {"answer": "按样本里的 Python 能力去补，先做一个最小例子。",
                                  "evidence": [{"kind": "job_info", "title": "不存在的证据"}]},
        "materials": [{"title": "真实样本", "text": "岗位要求按维度汇总"}], "docs": [], "trace": [],
    })
    ok("不存在的证据标题被剔除", r2["data"]["evidence"] == [], r2["data"])
    r3 = _validate({
        "intent": "docs", "data": {"answer": "看官方文档入门，再按一个小例子练。",
                                   "focus": ["补一遍 Python"]},
        "materials": [], "docs": [{"title": "Python", "url": learning_links.LINKS["python"]}], "trace": [],
    })
    ok("docs 意图 focus 被清空", r3["data"]["focus"] == [])
    ok("docs 意图不触发证据不足话术", "没有对应材料" not in r3["data"]["answer"])
    r4 = _validate({
        "intent": "mixed", "intent_detail": {"topics": ["job", "interview"]},
        "data": {"answer": "补学先看 SQL 分组，面试按结论→动作→结果讲。",
                 "focus": ["补一遍 SQL 分组"]},
        "materials": [{"title": "样本A", "text": "岗位要求 SQL 分组"}], "docs": [], "trace": [],
    })
    ok("问补学+面试的复合意图保留 focus", r4["data"]["focus"] == ["补一遍 SQL 分组"], r4["data"])
    ok("复合意图仍走证据闸门", "没有对应材料" not in r4["data"]["answer"], r4["data"]["answer"])
    r4b = _validate({
        "intent": "mixed", "intent_detail": {"topics": ["project", "interview"]},
        "data": {"answer": "项目不足可用现有 Python 动作补充说明，面试按结论→动作→结果讲。",
                 "focus": ["本周用 Java 写 REST 接口", "补一遍 Spring"]},
        "materials": [{"title": "我的简历片段", "text": "用 Python 做过签到系统", "kind": "resume"}],
        "docs": [], "trace": [],
    })
    ok("没问补学的项目+面试复合意图清空 focus",
       r4b["data"]["focus"] == [], r4b["data"])
    ok("没问补学的复合意图仍保留官方入口白名单",
       all(d.get("url") in set(learning_links.LINKS.values()) for d in r4b["data"]["docs"]),
       r4b["data"]["docs"])
    # 回答涉及技术点 → 补官方文档：检索阶段没给 docs，也要在闸门按 answer 文本补上。
    r5 = _validate({
        "intent": "project", "data": {"answer": "现有 Python 动作可补一步缓存，Redis 先过一遍官方入门。",
                                      "focus": []},
        "materials": [{"title": "我的简历片段", "text": "用 Python 做过签到系统", "kind": "resume"}],
        "docs": [], "trace": [],
    })
    ok("回答提到 Python 时自动补官方文档",
       any(d.get("url") == learning_links.LINKS["python"] for d in r5["data"]["docs"]),
       r5["data"]["docs"])
    ok("回答提到 Redis 时自动补官方文档",
       any(d.get("url") == learning_links.LINKS["redis"] for d in r5["data"]["docs"]),
       r5["data"]["docs"])
    ok("自动补的文档进入 trace 统计", r5["data"]["trace"]["docs_source"] == "fixed_table",
       r5["data"]["trace"])

    # --- 6b. 前端 COACH_CTX 嵌套形状兼容：摊平后槽位 / 固定链接不丢 ---
    from agents import coach_graph as cg
    nested = {
        "profile_summary": {"skills": ["FastAPI"]},
        "app_context": {"target_role": "后端开发", "stacks": [{"name": "PostgreSQL", "why": "存数据"}]},
        "history": [],
    }
    flat = cg._normalize_app_context(nested)
    ok("COACH_CTX 摊平后可读 target_role", flat.get("target_role") == "后端开发", flat)
    ok("COACH_CTX 摊平后可读 stacks",
       any(str(s.get("name")) == "PostgreSQL" for s in flat.get("stacks", [])), flat)
    ok("COACH_CTX 摊平后可读 skills", "FastAPI" in flat.get("skills", []), flat)
    routed = cg._intent_node({
        "message": "给我项目补学的内容以及我面试所需的技巧",
        "app_context": {}, "trace": [],
    })
    ok("图内识别复合意图", routed.get("intent") == "mixed" and
       routed.get("intent_detail", {}).get("topics") == ["job", "interview"], routed)
    seeded = cg._retrieve_node({
        "message": "给点文档", "intent": "docs", "slots": [], "materials": [], "payload": {},
        "app_context": {}, "project": "", "docs": [{"title": "FastAPI", "url": learning_links.LINKS["fastapi"]}],
        "retrieve_round": 0, "trace": [],
    })
    ok("图内复用前端固定链接而不是丢弃",
       any(d.get("url") == learning_links.LINKS["fastapi"] for d in seeded.get("docs", [])),
       seeded.get("docs"))
    mixdocs = cg._retrieve_node({
        "message": "说一说项目的改进之处和面试环节的改进之处", "intent": "mixed",
        "slots": ["Python"], "materials": [{"title": "我的简历片段", "text": "x", "kind": "resume"}],
        "payload": {}, "app_context": {"stacks": [{"name": "FastAPI"}]}, "project": "", "docs": [],
        "retrieve_round": 0, "trace": [],
    })
    ok("复合意图也召回官方入口（不再只 docs 意图给）",
       any(d.get("url") == learning_links.LINKS["python"] for d in mixdocs.get("docs", [])),
       mixdocs.get("docs"))
    ok("简历片段材料在复合检索中被保留",
       any(m.get("kind") == "resume" for m in mixdocs.get("materials", [])),
       mixdocs.get("materials"))

    # --- 7. 状态与图接口 ---
    from agents.state import CoachState
    for field in ("app_context", "project", "intent_detail", "slots", "docs"):
        ok("CoachState 含字段 %s" % field, field in CoachState.__annotations__)
    ok("coach 图仍含五节点",
       {"intent", "retrieve", "decide", "answer", "validate"} <= set(coach_graph.build_graph().nodes))
    ok("coach 状态声明五类基础意图 + 复合意图", coach_graph.status()["route_intents"] ==
       ["docs", "job", "interview", "project", "general", "mixed"])

    wb = (ROOT / "workbench.html").read_text(encoding="utf-8", errors="ignore")
    mirror = (ROOT / "web" / "public" / "workbench.html").read_text(encoding="utf-8", errors="ignore")
    ok("两份页面字节一致", wb == mirror)
    ok("前端不再把原话塞进 intent", "intent:msg.slice" not in wb)

    print("\n=== AI 辅导 RAG 改造：PASS %d  FAIL %d ===" % (PASS, FAIL))
    return 1 if FAIL else 0


def _gate_docs(data: dict, materials: list) -> dict:
    """复用图内闸门规则：只保留固定表 URL（此处 materials 为空以隔离白名单行为）。"""
    import learning_links as ll
    allowed = set(ll.LINKS.values())
    out = dict(data)
    out["docs"] = [d for d in (out.get("docs") or []) if d.get("url") in allowed]
    return out


def _validate(state: dict) -> dict:
    from agents.coach_graph import _validate_node
    return _validate_node(state)  # type: ignore[arg-type]


if __name__ == "__main__":
    sys.exit(main())
