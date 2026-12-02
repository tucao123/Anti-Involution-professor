#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""辅导专家图：intent → retrieve（按意图多路）→ decide → answer → validate（事实闸门）。

相对旧链路的实质增强：
  1. 本地规则先把问题判成 docs / job / interview / project / general 五类结构化意图；
  2. 检索按意图分流：docs 走 learning_doc + 固定链接表，interview 走岗位+话术双路，
     job / project 走岗位路（project 仅做查询扩展，不建用户索引）；
  3. validate 做事实闸门：URL 白名单、证据标题必须在 materials、focus 按意图收敛、
     证据不足给固定话术并追问一项。

会话上下文只保存在内存 thread，不存用户原文；/api/coach/delete 通过 delete_thread 清空。
"""
from __future__ import annotations

import re
import threading
import uuid
from typing import Any

import llm
import user_jd

from .state import CoachState
from .models import structured_call
from .fallback import legacy_generate, wrap_result

MAX_RETRIEVE_ROUNDS = 2
_TTL_SECONDS = 1800
_LOCK = threading.Lock()
_THREADS: dict[str, dict[str, Any]] = {}
ROUTE_INTENTS = ("docs", "job", "interview", "project", "general", "mixed")

# 证据不足时的固定话术：先说明边界，再追问一项具体问题。
NO_EVIDENCE_REPLY = (
    "当前向量库没有对应材料，我先按通用方向说明：把已知能力和目标岗位要求逐条对照，"
    "先补一个能动手验证的小例子。你能说说具体是哪个岗位、哪一段项目吗？"
)
_SALARY_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:k|K|万|元|月薪|年薪|%)")
_LONG_NUM_RE = re.compile(r"(?<!\w)\d{4,}(?!\w)")


def _intent_node(state: CoachState) -> dict[str, Any]:
    """本地规则抽结构化意图（docs/job/interview/project/general），原文只在本栈内存活。"""
    message = str(state.get("message") or "")
    app_context = dict(state.get("app_context") or {})
    try:
        import coach
        detail = coach.route_intent(message, app_context)
    except Exception:
        detail = {"intent": "general", "slots": [], "source": "local-rules", "pii_redacted": 0}
    intent = str(detail.get("intent") or "general")
    if intent not in ROUTE_INTENTS:
        # 旧规则产生的 plan / greet / skill_gap 等仍保留为 general，避免路由外意图进检索分支。
        intent = "general"
    trace = list(state.get("trace") or [])
    topics = list(detail.get("topics") or [intent])
    trace.append("intent: %s · topics=%s · slots=%d · pii_redacted=%s" % (
        intent, "+".join(topics), len(detail.get("slots") or []), detail.get("pii_redacted", 0)))
    return {"intent": intent, "intent_detail": detail,
            "slots": list(detail.get("slots") or []), "trace": trace}


def _retrieve_node(state: CoachState) -> dict[str, Any]:
    """按意图多路检索；前端已检索好的 materials 优先复用，docs 链接始终走固定表。"""
    from .tools import retrieve_job, retrieve_interview
    import hybrid
    import learning_links

    payload = dict(state.get("payload") or {})
    mats = list(state.get("materials") or [])
    intent = str(state.get("intent") or "general")
    slots = list(state.get("slots") or [])
    project = str(state.get("project") or "")
    app = dict(state.get("app_context") or {})
    rnd = int(state.get("retrieve_round") or 0) + 1
    trace = list(state.get("trace") or [])
    # 前端已完成固定链接查表时优先复用，图内不重复丢弃；图内只在为空时补查。
    docs: list[dict[str, str]] = [
        d for d in (state.get("docs") or []) if isinstance(d, dict) and d.get("url")]

    if intent == "docs" and not mats:
        try:
            r = hybrid.for_learning(payload, top_k=4, focus=str(state.get("message") or "")[:120],
                                    stacks=slots)
            mats = (r or {}).get("materials") or []
            if not docs:
                docs = (r or {}).get("docs") or []
            trace.append("retrieve docs: learning_doc %d 条 · 固定链接 %d 条" % (len(mats), len(docs)))
        except Exception:
            if not docs:
                docs = learning_links.links_for(slots)
    elif intent == "docs":
        if not docs:
            docs = learning_links.links_for(slots)

    # 复合/项目意图也要给官方入口：按 slots + 用户技术栈查固定表，只给真实命中的入口。
    if intent in ("mixed", "project", "job") and not docs:
        link_names = list(slots) + [
            str(s.get("name", ""))[:40] for s in (app.get("stacks") or []) if isinstance(s, dict)]
        docs = learning_links.links_for([n for n in link_names if n][:12])
        trace.append("retrieve links: 固定表 %d 条（%s）" % (len(docs), intent))

    if not mats and intent == "mixed":
        try:
            gaps = [str(x) for x in (app.get("gaps") or [])][:8]
            r = hybrid.for_coach_mixed(payload, top_k=4,
                                       focus=str(state.get("message") or "")[:120], gaps=gaps)
            mats = (r or {}).get("materials") or []
            trace.append("retrieve mixed: 岗位补学 + 面试话术 %d 条" % len(mats))
        except Exception:
            mats = []
    elif not mats and intent in ("interview",):
        try:
            gaps = [str(x) for x in (app.get("gaps") or [])][:8]
            r = retrieve_interview.invoke({
                "target_role": str(app.get("target_role") or payload.get("target_role") or ""),
                "focus": str(state.get("message") or "")[:120],
                "stage": str((app.get("interview") or {}).get("stage") or ""),
                "gaps_json": __import__("json").dumps(gaps, ensure_ascii=False),
            })
            mats = (r or {}).get("materials") or []
            trace.append("retrieve interview: 岗位+话术双路 %d 条" % len(mats))
        except Exception:
            mats = []
    elif not mats and intent in ("job", "project", "general"):
        # project 只做查询扩展：项目事实进 focus，不新建任何用户索引、不写库。
        focus = "、".join(x for x in (project, str(state.get("message") or "")[:120]) if x)
        try:
            r = retrieve_job.invoke({
                "target_role": str(app.get("target_role") or payload.get("target_role") or ""),
                "skills": "、".join(slots[:8]),
                "scene": "coach", "focus": focus[:200],
            })
            mats = (r or {}).get("materials") or []
            trace.append("retrieve %s: 岗位路 %d 条（project 仅作查询扩展）" % (intent, len(mats)))
        except Exception:
            mats = []

    trace.append("retrieve round %d: %d materials, %d docs" % (rnd, len(mats), len(docs)))
    return {"materials": mats, "docs": docs, "retrieve_round": rnd, "trace": trace}


def _decide_node(state: CoachState) -> dict[str, Any]:
    """证据是否够：docs 有固定链接即够；general 不补检索；其余按证据数决定。"""
    mats = state.get("materials") or []
    docs = state.get("docs") or []
    rnd = int(state.get("retrieve_round") or 0)
    intent = str(state.get("intent") or "general")
    if intent in ("docs", "general"):
        enough = True
    else:
        enough = len(mats) >= 2 or rnd >= MAX_RETRIEVE_ROUNDS
    trace = list(state.get("trace") or [])
    trace.append("decide: enough=%s (round=%d)" % (enough, rnd))
    return {"evidence_enough": bool(enough), "trace": trace}


def route_after_decide(state: CoachState) -> str:
    return "answer" if state.get("evidence_enough") else "retrieve"


def _answer_node(state: CoachState, connection) -> dict[str, Any]:
    payload = {
        "message": str(state.get("message") or "")[:400],
        "career_context": str(state.get("career_context") or ""),
        "intent": str(state.get("intent") or "general"),
        "topics": list((state.get("intent_detail") or {}).get("topics") or []),
        "slots": list(state.get("slots") or []),
        "app_context": dict(state.get("app_context") or {}),
        "project": str(state.get("project") or "")[:600],
        "docs": list(state.get("docs") or []),
        "history": list(state.get("history") or [])[-6:],
        "materials": list(state.get("materials") or []),
    }
    task = "coach"
    r = structured_call(task, llm.COACH_SYSTEM_PROMPT, llm.TASKS[task], payload, connection)
    trace = list(state.get("trace") or [])
    if r.get("ok"):
        trace.append("generate: langchain structured")
        return {"data": r["data"], "provider": r.get("provider"),
                "credential_scope": r.get("credential_scope", "server"),
                "model": r.get("model"), "validated": True, "trace": trace, "error": ""}
    try:
        out = legacy_generate(task, payload, connection)
        trace.append("generate: legacy fallback (%s)" % r.get("reason", "unknown"))
        return {"data": out["data"], "provider": "qwen", "model": out.get("model"),
                "validated": True, "trace": trace, "error": ""}
    except llm.LLMUnavailable as exc:
        trace.append("generate: unavailable (%s)" % exc)
        return {"data": None, "error": str(exc), "trace": trace}


def _scrub_answer(text: str) -> str:
    """剥掉样本里的薪酬 / 百分比 / 长数字，避免模型复述片段数值。"""
    out = _SALARY_RE.sub("（数值以原文为准）", str(text or ""))
    return _LONG_NUM_RE.sub("（数值以原文为准）", out)[:500]


def _validate_node(state: CoachState) -> dict[str, Any]:
    """事实闸门：URL 白名单、证据标题锚定、focus 按意图、证据不足固定话术。"""
    data = state.get("data")
    trace = list(state.get("trace") or [])
    if not data:
        return {"validated": False, "trace": trace}
    try:
        clean = llm.validate_output("coach", dict(data))
        import learning_links
        allowed = set(learning_links.LINKS.values())
        mats = list(state.get("materials") or [])
        titles = {str(m.get("title") or "") for m in mats if isinstance(m, dict)}
        intent = str(state.get("intent") or "general")
        topics = list((state.get("intent_detail") or {}).get("topics") or [intent])
        wants_plan = intent in ("job", "general") or (
            intent == "mixed" and "job" in topics)

        # 1. URL 只认固定表；前端传来的 docs 也再过一次白名单。
        docs = [d for d in (clean.get("docs") or []) if d.get("url") in allowed]
        if not docs:
            docs = [d for d in (state.get("docs") or []) if d.get("url") in allowed]

        # 2. evidence 标题必须在本次 materials 里，否则剔除。
        clean["evidence"] = [e for e in (clean.get("evidence") or [])
                             if e.get("title") in titles][:8]

        # 3. focus 只在用户明确问补学 / 学习 / 计划时保留；没问就不给补学动作。
        if not wants_plan:
            clean["focus"] = []

        # 4. answer 不复述样本数值；证据不足给固定话术并追问一项。
        answer = _scrub_answer(clean.get("answer") or "")
        need_evidence = intent in ("docs", "job", "interview", "project", "mixed")
        if need_evidence and not mats and not docs:
            answer = NO_EVIDENCE_REPLY
            trace.append("gate: 证据不足 → 固定话术并追问")
        clean["answer"] = answer

        # 5. 回答里只要提到技术点就补官方文档入口（确定性查固定表，不生成 URL）。
        #    这一步必须在 answer 生成后做：检索阶段只能按用户问题里的槽位查，查不到回答新提到的技术。
        seen_urls = {d.get("url") for d in docs}
        for d in learning_links.links_in_text(answer):
            if d.get("url") not in seen_urls:
                seen_urls.add(d.get("url"))
                docs.append(d)
        clean["docs"] = docs[:8]

        clean["trace"] = {"intent": intent, "retrieved": len(mats),
                          "docs_source": "fixed_table" if docs else "none"}
        trace.append("gate: docs=%d evidence=%d focus=%d wants_plan=%s" % (
            len(docs), len(clean["evidence"]), len(clean.get("focus") or []), wants_plan))
        return {"data": clean, "validated": True, "trace": trace}
    except Exception as exc:
        trace.append("validate: rejected (%s)" % type(exc).__name__)
        return {"validated": False, "trace": trace}


def build_graph(connection=None):
    from langgraph.graph import StateGraph, START, END
    g = StateGraph(CoachState)
    g.add_node("intent", _intent_node)
    g.add_node("retrieve", _retrieve_node)
    g.add_node("decide", _decide_node)
    g.add_node("answer", lambda s: _answer_node(s, connection))
    g.add_node("validate", _validate_node)
    g.add_edge(START, "intent")
    g.add_edge("intent", "retrieve")
    g.add_edge("retrieve", "decide")
    g.add_conditional_edges("decide", route_after_decide, {"retrieve": "retrieve", "answer": "answer"})
    g.add_edge("answer", "validate")
    g.add_edge("validate", END)
    return g


def _normalize_app_context(value: dict[str, Any] | None) -> dict[str, Any]:
    """兼容前端 COACH_CTX 的嵌套形状，摊平成图内可直接读取的结构化摘要。

    前端形状：{profile_summary:{...}, app_context:{...}, history:[...]}
    图内形状：{target_role, skills, stacks, gaps, interview, ...}
    """
    raw = dict(value or {})
    inner = raw.get("app_context")
    if isinstance(inner, dict):
        ctx = dict(inner)
        prof = raw.get("profile_summary")
        if isinstance(prof, dict):
            if not ctx.get("skills") and prof.get("skills"):
                ctx["skills"] = list(prof["skills"])[:12]
            ctx.setdefault("profile_summary", prof)
        if raw.get("history") and not ctx.get("history"):
            ctx["history"] = raw["history"]
        return ctx
    prof = raw.get("profile_summary")
    if isinstance(prof, dict) and not raw.get("skills") and prof.get("skills"):
        raw["skills"] = list(prof["skills"])[:12]
    return raw


def run(message: str, career_context: str = "", materials: list | None = None,
        history: list | None = None, thread_id: str | None = None,
        connection: dict[str, Any] | None = None,
        app_context: dict[str, Any] | None = None,
        project: str = "", docs: list | None = None) -> dict[str, Any]:
    """对外入口：执行辅导图，会话 thread 只在内存、可删除。"""
    import time
    tid = thread_id or ("coach-lg-" + uuid.uuid4().hex[:16])
    with _LOCK:
        now = time.time()
        for k in [k for k, v in _THREADS.items() if now - v["last"] > _TTL_SECONDS]:
            _THREADS.pop(k, None)
        th = _THREADS.setdefault(tid, {"created": now, "last": now, "turn": 0})
        th["last"] = now
        th["turn"] += 1
        turn = th["turn"]
    ctx = _normalize_app_context(app_context)
    app = build_graph(connection).compile()
    out = app.invoke({
        "task": "coach", "message": message, "career_context": career_context,
        "payload": {"target_role": str(ctx.get("target_role") or "")},
        "app_context": ctx, "project": str(project or "")[:600],
        "materials": list(materials or []), "docs": list(docs or []),
        "history": list(history or []),
        "retrieve_round": 0, "trace": [], "thread_id": tid,
    }, config={"recursion_limit": 12})
    if not out.get("data"):
        raise llm.LLMUnavailable(str(out.get("error") or "GENERATE_FAILED"))
    result = wrap_result({
        "ok": True, "provider": out.get("provider") or "qwen",
        "credential_scope": out.get("credential_scope", "server"),
        "model": out.get("model") or llm.status()["model"],
        "validated": bool(out.get("validated")), "data": out["data"],
        "trace": out.get("trace", []), "framework": "langgraph", "graph": "coach",
        "session_id": tid, "turn": turn,
    })
    return result


def delete_thread(thread_id: str) -> bool:
    with _LOCK:
        return _THREADS.pop(thread_id or "", None) is not None


def status() -> dict[str, Any]:
    with _LOCK:
        return {"ok": True, "active_threads": len(_THREADS),
                "max_retrieve_rounds": MAX_RETRIEVE_ROUNDS,
                "route_intents": list(ROUTE_INTENTS),
                "storage": "in-memory-only · 原文零落盘", "framework": "langgraph"}
