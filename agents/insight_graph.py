#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""洞察专家图：extract_fields → retrieve → reading/focus → validate → END。

新旧等价性：节点产出的 reading/focus 仍来自同一套 system prompt + 同一份 Pydantic schema，
校验仍走 llm.validate_output（含术语替换）。图只是把链路显式化、节点可观测。
"""
from __future__ import annotations

from typing import Any

import llm

from .state import InsightState
from .models import structured_call
from .fallback import legacy_generate, wrap_result


def _extract_fields(state: InsightState) -> dict[str, Any]:
    """解析字段节点：payload 由前端/本地 VLM 已解析好，这里只做归一化与审计。"""
    payload = dict(state.get("payload") or {})
    trace = list(state.get("trace") or [])
    trace.append("extract_fields: %d fields" % len(payload))
    return {"payload": payload, "trace": trace}


def _retrieve(state: InsightState) -> dict[str, Any]:
    """检索节点：优先用前端已检索的 materials（免重复查库），缺失时由工具补检索。"""
    from .tools import retrieve_job
    import json
    payload = state.get("payload") or {}
    mats = payload.get("materials") or []
    trace = list(state.get("trace") or [])
    if not mats:
        try:
            r = retrieve_job.invoke({
                "target_role": str(payload.get("target_role") or ""),
                "skills": str(payload.get("skills") or ""),
                "scene": "insight",
                "focus": str(payload.get("target_role") or ""),
            })
            mats = (r or {}).get("materials") or []
        except Exception:
            mats = []
    trace.append("retrieve: %d materials" % len(mats))
    payload = dict(payload)
    payload["materials"] = mats
    return {"payload": payload, "materials": mats, "trace": trace}


def _generate(state: InsightState, connection: dict[str, Any] | None) -> dict[str, Any]:
    """生成节点：structured output 主路径 + legacy 降级。"""
    payload = dict(state.get("payload") or {})
    task = "insight"
    r = structured_call(task, llm.INSIGHT_SYSTEM_PROMPT, llm.TASKS[task], payload, connection)
    trace = list(state.get("trace") or [])
    if r.get("ok"):
        trace.append("generate: langchain structured")
        return {"data": r["data"], "provider": r.get("provider"),
                "credential_scope": r.get("credential_scope", "server"),
                "model": r.get("model"), "validated": True, "trace": trace, "error": ""}
    # 降级：沿用现有 llm.generate（内部已含 JSON mode 重试 + 校验）
    try:
        out = legacy_generate(task, payload, connection)
        trace.append("generate: legacy fallback (%s)" % r.get("reason", "unknown"))
        return {"data": out["data"], "provider": "qwen", "model": out.get("model"),
                "validated": True, "trace": trace, "error": ""}
    except llm.LLMUnavailable as exc:
        trace.append("generate: unavailable (%s)" % exc)
        return {"data": None, "error": str(exc), "trace": trace}


def _validate(state: InsightState) -> dict[str, Any]:
    """校验节点：双保险（structured 已在 models 校验一次，这里再过 SCHEMA）。"""
    data = state.get("data")
    trace = list(state.get("trace") or [])
    if not data:
        return {"validated": False, "trace": trace}
    try:
        clean = llm.validate_output("insight", dict(data))
        trace.append("validate: ok")
        return {"data": clean, "validated": True, "trace": trace}
    except Exception:
        trace.append("validate: fallback-legacy-retry")
        return {"validated": False, "trace": trace}


def build_graph():
    from langgraph.graph import StateGraph, START, END
    g = StateGraph(InsightState)
    g.add_node("extract_fields", _extract_fields)
    g.add_node("retrieve", _retrieve)
    # 生成/校验节点需要 connection，用闭包注入
    def make_gen(connection):
        def node(s): return _generate(s, connection)
        return node
    g.add_node("generate", make_gen(None))
    g.add_node("validate", _validate)
    g.add_edge(START, "extract_fields")
    g.add_edge("extract_fields", "retrieve")
    g.add_edge("retrieve", "generate")
    g.add_edge("generate", "validate")
    g.add_edge("validate", END)
    return g


def run(payload: dict[str, Any], connection: dict[str, Any] | None = None) -> dict[str, Any]:
    """对外入口：构建图并执行，返回与 /api/llm 同形状结果。

    connection 通过闭包注入生成节点（图结构不携带凭据，避免进 checkpointer）。
    """
    from langgraph.graph import StateGraph, START, END
    g = StateGraph(InsightState)
    g.add_node("extract_fields", _extract_fields)
    g.add_node("retrieve", _retrieve)
    g.add_node("generate", lambda s: _generate(s, connection))
    g.add_node("validate", _validate)
    g.add_edge(START, "extract_fields")
    g.add_edge("extract_fields", "retrieve")
    g.add_edge("retrieve", "generate")
    g.add_edge("generate", "validate")
    g.add_edge("validate", END)
    app = g.compile()
    out = app.invoke({"task": "insight", "payload": dict(payload or {}), "trace": []},
                     config={"recursion_limit": 6})
    if not out.get("data"):
        raise llm.LLMUnavailable(str(out.get("error") or "GENERATE_FAILED"))
    result = wrap_result({
        "ok": True, "provider": out.get("provider") or "qwen",
        "credential_scope": out.get("credential_scope", "server"),
        "model": out.get("model") or llm.status()["model"],
        "validated": bool(out.get("validated")),
        "data": out["data"], "trace": out.get("trace", []),
        "framework": "langgraph", "graph": "insight",
    })
    return result
