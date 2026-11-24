#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""辅导专家图：intent → retrieve → decide（可补检索一次）→ answer → validate。

相对旧链路的实质增强：decide 节点判断证据是否足够，不够可回 retrieve 再查一轮
（recursion_limit 限制，最多 2 轮）。会话上下文只保存在内存 thread，
不存用户原文；/api/coach/delete 通过 delete_thread 清空。
"""
from __future__ import annotations

import json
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


def _intent_node(state: CoachState) -> dict[str, Any]:
    """本地规则抽意图（复用 coach 的规则，脱敏后），原文只在本栈内存活。"""
    message = str(state.get("message") or "")
    clean, pii_hits, pii_kinds = user_jd.redact(message[:600])
    try:
        import coach
        intent = coach._detect_intent(clean)
    except Exception:
        intent = "general"
    del clean
    trace = list(state.get("trace") or [])
    trace.append("intent: %s · pii_redacted=%d" % (intent, pii_hits))
    return {"intent": intent, "trace": trace}


def _retrieve_node(state: CoachState) -> dict[str, Any]:
    from .tools import retrieve_job
    payload = state.get("payload") or {}
    mats = list(state.get("materials") or [])
    rnd = int(state.get("retrieve_round") or 0) + 1
    trace = list(state.get("trace") or [])
    if not mats:
        try:
            r = retrieve_job.invoke({
                "target_role": str(payload.get("target_role") or ""),
                "skills": str(payload.get("skills") or ""),
                "scene": "coach",
                "focus": str(state.get("intent") or state.get("message") or "")[:120],
            })
            mats = (r or {}).get("materials") or []
        except Exception:
            mats = []
    trace.append("retrieve round %d: %d materials" % (rnd, len(mats)))
    return {"materials": mats, "retrieve_round": rnd, "trace": trace}


def _decide_node(state: CoachState) -> dict[str, Any]:
    """判断证据是否够：本地启发式（无需再调模型），证据少且未到上限则补检索一次。"""
    mats = state.get("materials") or []
    rnd = int(state.get("retrieve_round") or 0)
    intent = str(state.get("intent") or "")
    enough = len(mats) >= 2 or rnd >= MAX_RETRIEVE_ROUNDS or intent in ("general", "smalltalk")
    trace = list(state.get("trace") or [])
    trace.append("decide: enough=%s (round=%d)" % (enough, rnd))
    return {"evidence_enough": bool(enough), "trace": trace}


def route_after_decide(state: CoachState) -> str:
    return "answer" if state.get("evidence_enough") else "retrieve"


def _answer_node(state: CoachState, connection) -> dict[str, Any]:
    payload = {
        "message": str(state.get("message") or "")[:400],
        "career_context": str(state.get("career_context") or ""),
        "intent": str(state.get("intent") or ""),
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


def _validate_node(state: CoachState) -> dict[str, Any]:
    data = state.get("data")
    trace = list(state.get("trace") or [])
    if not data:
        return {"validated": False, "trace": trace}
    try:
        clean = llm.validate_output("coach", dict(data))
        trace.append("validate: ok")
        return {"data": clean, "validated": True, "trace": trace}
    except Exception:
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


def run(message: str, career_context: str = "", materials: list | None = None,
        history: list | None = None, thread_id: str | None = None,
        connection: dict[str, Any] | None = None) -> dict[str, Any]:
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
    app = build_graph(connection).compile()
    out = app.invoke({
        "task": "coach", "message": message, "career_context": career_context,
        "payload": {"target_role": career_context, "skills": ""},
        "materials": list(materials or []), "history": list(history or []),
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
                "storage": "in-memory-only · 原文零落盘", "framework": "langgraph"}
