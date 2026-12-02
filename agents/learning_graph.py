#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定向学习图（减法版）：岗位证据检索 → 技术栈方向生成 → 结构/链接校验。

输出只有「技术栈顺序图 + 官方文档链接」：不排周次、不做起点校准、不读写画像。
红线：状态里只放缺口短句、岗位摘要与脱敏检索证据；用户原文不进 checkpointer；
结构化输出仍走 llm 的 PII / C 级外发闸门与 Pydantic 校验；链接只来自固定字典。
"""
from __future__ import annotations

import re
from typing import Any

import llm
import learning_links

from .state import LearningState
from .models import structured_call
from .fallback import legacy_generate, wrap_result

TASK = "learning_path"

# 缺口短句归一化为技术栈名的停用词：去掉「本周 / 写 3 条 / 练一次」这类动作包装
_ACTION_WORDS = re.compile(r"(本周|这周|写\s*\d+\s*条|练一次|做一遍|至少|完成\s*\d+|一个|一次)")
_JOB_CODE = re.compile(r"(?<![A-Za-z])[A-Z]{1,3}\d{4,}(?![A-Za-z])")
_NO_EVIDENCE_NOTE = "本次岗位样本不足，按岗位方向给通用方向"


def _normalize_gap(text: str) -> str:
    """把 ShortAction 动作短句归一化为稳定技术栈名。"""
    s = _ACTION_WORDS.sub("", str(text or "").strip())
    s = re.sub(r"[，。、：:；;]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" 的了吧")
    return s[:60] or str(text or "")[:60]


def _scrub(text: str, limit: int) -> str:
    """去掉岗位编号与模型可能自带的 URL，顺带压缩空白。"""
    s = _JOB_CODE.sub("样本岗位", str(text or ""))
    s = re.sub(r"https?://\S+", "", s)
    return re.sub(r"\s+", " ", s).strip()[:limit]


# 练法 / 自测里若出现这些词，说明模型违反了「不承诺周期 / 机构 / 证书」的硬限制，直接丢弃该字段
_BANNED_HOW = re.compile(
    r"(https?://|第\s*\d+\s*周|每周|\d+\s*(小时|课时|天|个月)|课程|书籍|机构|价格|"
    r"¥|￥|\d+\s*元|证书|认证|考试|报名|购买|承诺|保证)")


def _clean_practice(text: str) -> str:
    """练法 / 自测的闸门：命中硬限制词就整条丢弃，否则脱敏后限长。"""
    s = str(text or "").strip()
    if not s or _BANNED_HOW.search(s):
        return ""
    return _scrub(s, 160)


def _basis_of(name: str, gaps: list, materials: list) -> str:
    """依据来源由服务端判定：缺口命中 > 岗位样本命中 > 通用推测。不让模型自标。"""
    token = re.sub(r"[\s_\-（）()]+", "", str(name or "").lower())
    if not token:
        return "通用推测"
    for gap in (gaps or [])[:8]:
        if token in re.sub(r"[\s_\-（）()]+", "", str(gap or "").lower()):
            return "补学缺口"
    for mat in (materials or [])[:6]:
        if not isinstance(mat, dict):
            continue
        hay = re.sub(r"[\s_\-（）()]+", "", (
            str(mat.get("text") or "") + str(mat.get("title") or "")).lower())
        if token in hay:
            return "岗位样本"
    return "通用推测"


def _retrieve_node(state: LearningState) -> dict[str, Any]:
    """岗位证据检索：前端证据优先，缺省时现场检索；异常吞掉但如实记录。"""
    from .tools import retrieve_job
    mats = list(state.get("materials") or [])
    trace = list(state.get("trace") or [])
    if not mats:
        try:
            r = retrieve_job.invoke({
                "target_role": str(state.get("role") or ""),
                "skills": "、".join(list(state.get("skills") or [])[:10]),
                "scene": "insight",
                "focus": "、".join(list(state.get("gaps") or [])[:6])[:120],
            })
            mats = (r or {}).get("materials") or []
        except Exception:
            mats = []
    trace.append("retrieve: %d job materials" % len(mats))
    return {"materials": mats, "trace": trace}


def _generate_node(state: LearningState, connection) -> dict[str, Any]:
    payload = {
        "gaps": [_normalize_gap(x) for x in (state.get("gaps") or [])[:6]],
        "role": str(state.get("role") or "")[:80],
        "career_context": str(state.get("career_context") or "")[:1200],
        "materials": list(state.get("materials") or [])[:6],
    }
    trace = list(state.get("trace") or [])
    r = structured_call(TASK, llm.LEARNING_PATH_SYSTEM_PROMPT, llm.TASKS[TASK],
                        payload, connection)
    if r.get("ok"):
        trace.append("generate: langchain structured")
        return {"data": r["data"], "provider": r.get("provider"),
                "credential_scope": r.get("credential_scope", "server"),
                "model": r.get("model"), "validated": True, "trace": trace, "error": ""}
    try:
        out = legacy_generate(TASK, payload, connection)
        trace.append("generate: legacy fallback (%s)" % r.get("reason", "unknown"))
        return {"data": out["data"], "provider": out.get("provider", "qwen"),
                "credential_scope": out.get("credential_scope", "server"),
                "model": out.get("model"), "validated": True, "trace": trace, "error": ""}
    except llm.LLMUnavailable as exc:
        trace.append("generate: unavailable (%s)" % exc)
        return {"data": None, "error": str(exc), "trace": trace}


def _validate_node(state: LearningState) -> dict[str, Any]:
    """Pydantic 结构校验 → 文本脱敏 → 固定字典挂链接；查不到就留空。"""
    data = state.get("data")
    trace = list(state.get("trace") or [])
    if not data:
        return {"validated": False, "trace": trace}
    try:
        clean = llm.validate_output(TASK, dict(data))
    except Exception as exc:
        trace.append("validate: rejected (%s)" % type(exc).__name__)
        return {"validated": False, "trace": trace}

    note = _scrub(clean.get("note"), 260)
    if not state.get("materials") and _NO_EVIDENCE_NOTE not in note:
        note = (note + "；" + _NO_EVIDENCE_NOTE)[:260]
    clean["note"] = note

    # step 规范化：旧输出（无 step）退化为一项一步；新输出允许相同 step 并行，但不许倒退
    raw_stacks = (data.get("stacks") or []) if isinstance(data, dict) else []
    declared = any(str(x.get("step", "")).strip() for x in raw_stacks if isinstance(x, dict))
    prev = 0
    linked = 0
    gaps = list(state.get("gaps") or [])
    materials = list(state.get("materials") or [])
    for idx, item in enumerate(clean.get("stacks") or []):
        item["name"] = _scrub(item.get("name"), 40) or str(item.get("name") or "")[:40]
        item["why"] = _scrub(item.get("why"), 160)
        item["link"] = learning_links.link_for(item["name"])
        item["how"] = _clean_practice(item.get("how"))
        item["check"] = _clean_practice(item.get("check"))
        item["basis"] = _basis_of(item["name"], gaps, materials)
        linked += bool(item["link"])
        if declared:
            try:
                step = int(item.get("step") or 0)
            except (TypeError, ValueError):
                step = 0
            step = min(8, max(1, step))
            item["step"] = max(step, prev)
        else:
            item["step"] = idx + 1
        prev = item["step"]
    trace.append("validate: ok (stacks=%d linked=%d)" % (len(clean.get("stacks") or []), linked))
    return {"data": clean, "validated": True, "trace": trace}


def build_graph(connection=None):
    from langgraph.graph import StateGraph, START, END
    g = StateGraph(LearningState)
    g.add_node("retrieve", _retrieve_node)
    g.add_node("generate", lambda s: _generate_node(s, connection))
    g.add_node("validate", _validate_node)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "generate")
    g.add_edge("generate", "validate")
    g.add_edge("validate", END)
    return g


def run(gaps: list | None = None, role: str = "", career_context: str = "",
        materials: list | None = None,
        connection: dict[str, Any] | None = None) -> dict[str, Any]:
    """对外入口：生成按学习顺序排列的技术栈方向。"""
    app = build_graph(connection).compile()
    out = app.invoke({
        "task": TASK,
        "gaps": [_normalize_gap(x) for x in (gaps or [])[:6]],
        "role": str(role or "")[:80],
        "career_context": str(career_context or "")[:1200],
        "materials": list(materials or []),
        "trace": [],
    }, config={"recursion_limit": 10})
    if not out.get("data"):
        raise llm.LLMUnavailable(str(out.get("error") or "GENERATE_FAILED"))
    return wrap_result({
        "ok": True,
        "provider": out.get("provider") or "qwen",
        "credential_scope": out.get("credential_scope", "server"),
        "model": out.get("model") or llm.status()["model"],
        "validated": bool(out.get("validated")),
        "data": out["data"],
        "trace": out.get("trace", []),
        "graph": "learning_path",
    })


def status() -> dict[str, Any]:
    return {"ok": True,
            "nodes": ["retrieve", "generate", "validate"],
            "storage": "local browser only · no profile write",
            "framework": "langgraph"}
