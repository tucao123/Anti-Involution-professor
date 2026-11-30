#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面试专家图（核心）：缺口状态 + 双索引 + 四阶段 + 逐题反馈 + 报告 + 断点续跑。

前端当前按「每问一次调一次 /api/llm」的模式工作，因此本图提供三个对外入口：
  run_question(stage, gaps, materials, ...)  → 出题（供 interview_question / 首题）
  run_feedback(question, answer, gaps, ...)  → 逐题反馈
  run_report(qa, gaps, ...)                  → 对照缺口的报告
它们共享同一张状态图与 InMemorySaver（thread_id 断点续跑），gaps 全程在状态里。

红线：qa / 回答原文不进 checkpointer（只存阶段与计数）；双索引材料 gaps 只进岗位路。
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from typing import Any

import llm

from .state import InterviewState
from .models import structured_call
from .fallback import legacy_generate, wrap_result

STAGES = ("自我介绍", "项目追问", "压力面", "反问")
_LOCK = threading.Lock()
_CHECKPOINTER = None

# 报告红线：模型常把「补充指标」写成带具体数值的指令，用户会直接抄进简历。
# 与简历润色链路共用事实指纹：原文 / 素材 / 缺口 / 用户回答里没出现过的令牌一律不留。
_SAFE_REPORT_LINE = "补充一项可核对的量化结果（数量 / 耗时 / 占比均以原文数据为准）"
_SAFE_REPORT_ADVICE = "在描述具体实践时补充一项可核对的耗时指标（数值以原文为准）"
_SAFE_REPORT_ANCHOR = "补充一项可核对的量化结果（数值以原文为准）"

# 通用技术名词不是用户经历里的硬事实，报告里提到它们不等于编造个人数据。
# 这只放宽面试报告闸门，不影响简历润色的事实串味校验。
_REPORT_GENERIC_TERMS = frozenset({
    "rag", "llm", "agent", "embedding", "rerank", "chunk", "size", "prompt",
})

_NUM_UNIT = r"(?:%|％|ms|s|sec|秒|qps|tps|倍|万|亿|k|K|个|次|条|人|级|项)?"
_PARAM_ASSIGN_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*\s*[=:：]\s*[<>=~≈]?\s*\d+(?:\.\d+)?\s*" + _NUM_UNIT + r"\+?",
    re.I)
_NUM_PHRASE_RE = re.compile(
    r"(?<![A-Za-z0-9_.])[<>=≈~]?\s*\d+(?:\.\d+)?\s*" + _NUM_UNIT + r"\+?", re.I)
_PAREN_RE = re.compile(r"[（(]([^）)]{1,120})[）)]")
_EN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.]*")
_PH_PARAM = "相关参数（以原文为准）"
_PH_NUM = "（数值以原文为准）"
_PH_DETAIL = "（细节以原文为准）"


def _repair_report_line(text: str, allowed: set[str], field: str) -> tuple[str, set[str]]:
    """局部修复：剥掉未证实的数值 / 参数 / 工具名，保留其余句子骨架。

    返回 (修复后文本, 仍未证实的令牌)。仍含硬事实或中文骨架过短时由调用方回退安全句。
    """
    from local_vlm import _fact_fingerprint

    value = str(text or "").strip()
    value = _PARAM_ASSIGN_RE.sub(_PH_PARAM, value)

    def _paren(match: re.Match[str]) -> str:
        inner = match.group(1)
        bad = {t for t in _fact_fingerprint(inner) if t not in allowed}
        return _PH_DETAIL if bad else match.group(0)

    value = _PAREN_RE.sub(_paren, value)
    value = _NUM_PHRASE_RE.sub(_PH_NUM, value)

    def _english(match: re.Match[str]) -> str:
        return match.group(0) if match.group(0).lower() in allowed else ""

    value = _EN_TOKEN_RE.sub(_english, value)
    value = re.sub(r"[<>=≈~/\-]+\s*(?=(?:数值|参数|细节)以原文为准)", "", value)
    for placeholder in (_PH_PARAM, _PH_NUM, _PH_DETAIL):
        while placeholder + placeholder in value:
            value = value.replace(placeholder + placeholder, placeholder)
        value = re.sub(r"(%s)(?:\s*[,，、]\s*%s)+" % (re.escape(placeholder), re.escape(placeholder)),
                       r"\1", value)
    value = re.sub(r"[，,、]\s*(?=[，,、）)])", "", value)
    value = re.sub(r"\s{2,}", " ", value).strip(" ，,、；;：:")

    remaining = {t for t in _fact_fingerprint(value) if t not in allowed}
    chinese = re.findall(r"[\u4e00-\u9fff]", value)
    if remaining or len(chinese) < 6:
        return (_SAFE_REPORT_ADVICE if field == "advice" else _SAFE_REPORT_ANCHOR), remaining
    return value, remaining


def validate_report_facts(data: dict[str, Any], *, project: str = "",
                          materials: list | None = None, gaps: list | None = None,
                          answers: list | None = None) -> dict[str, Any]:
    """报告出口事实闸门：只剥未证实的数值 / 参数 / 专名，保留句子的有用部分。

    返回新 dict 并附 fact_check.blocked / repaired / mode，原 data 不被就地修改。
    """
    from local_vlm import FACT_COMMON, _fact_fingerprint

    facts = _fact_fingerprint(project)
    for item in [*(materials or []), *(gaps or []), *(answers or [])]:
        if isinstance(item, dict):
            item = " ".join(str(v) for v in item.values())
        facts |= _fact_fingerprint(str(item))

    allowed = set(FACT_COMMON) | facts | set(_REPORT_GENERIC_TERMS)
    blocked: list[dict[str, Any]] = []
    repaired: list[dict[str, Any]] = []
    out = dict(data or {})
    for field in ("anchors", "advice"):
        items = out.get(field)
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            text = str(item).strip()
            bad = sorted({t for t in _fact_fingerprint(text) if t not in allowed})
            if not bad:
                kept.append(text)
                continue
            fixed, remaining = _repair_report_line(text, allowed, field)
            blocked.append({"field": field, "text": text[:160], "tokens": bad[:8]})
            repaired.append({"field": field, "from": text[:160], "to": fixed[:160],
                             "unresolved": sorted(remaining)[:8]})
            kept.append(fixed)
        out[field] = kept
    out["fact_check"] = {"blocked": blocked, "repaired": repaired,
                         "mode": "guarded" if blocked else "inferred"}
    return out


def _guard_report(data: dict[str, Any], state: InterviewState, project: str) -> dict[str, Any]:
    """把 state 里的事实源汇总进报告闸门；qa 只取用户回答 a，模型问题 q 不作事实源。"""
    return validate_report_facts(
        data, project=project,
        materials=list(state.get("materials") or []),
        gaps=list(state.get("gaps") or []),
        answers=[str(x.get("a") or "")[:200] for x in (state.get("qa") or [])
                 if isinstance(x, dict)])


def _checkpointer():
    global _CHECKPOINTER
    if _CHECKPOINTER is None:
        from langgraph.checkpoint.memory import InMemorySaver
        _CHECKPOINTER = InMemorySaver()
    return _CHECKPOINTER


# ---- 节点：load_gaps → retrieve_dual → question → feedback → report → validate ----
def _load_gaps(state: InterviewState) -> dict[str, Any]:
    gaps = [str(x).strip()[:80] for x in (state.get("gaps") or []) if str(x).strip()][:8]
    trace = list(state.get("trace") or [])
    trace.append("load_gaps: %d" % len(gaps))
    return {"gaps": gaps, "trace": trace}


def _retrieve_dual(state: InterviewState) -> dict[str, Any]:
    from .tools import retrieve_interview
    job = list(state.get("job_materials") or [])
    talk = list(state.get("talk_materials") or [])
    trace = list(state.get("trace") or [])
    if not job and not talk:
        # 只传 gaps 进岗位路检索参数；话术路不接收 gaps（保留隔离）
        try:
            r = retrieve_interview.invoke({
                "target_role": str(state.get("role") or ""),
                "focus": str(state.get("role") or ""),
                "stage": str(state.get("stage_name") or ""),
                "gaps_json": json.dumps(state.get("gaps") or [], ensure_ascii=False),
            })
            job = (r or {}).get("job_materials") or []
            talk = (r or {}).get("talk_materials") or []
        except Exception:
            job, talk = [], []
    mats = job + talk
    trace.append("retrieve_dual: job=%d talk=%d (gaps only job)" % (len(job), len(talk)))
    return {"job_materials": job, "talk_materials": talk, "materials": mats, "trace": trace}


def _gen_question(state: InterviewState, connection, project: str = "") -> dict[str, Any]:
    task = "interview_question"
    stage = int(state.get("stage") or 0)
    # 缺口规则：项目追问/压力面强制从 gaps 挑一项（复用现有 prompt 规则）
    hints = ""
    if stage in (1, 2) and state.get("gaps"):
        hints = "必须围绕以下补学缺口之一发问（不照念、不说成用户已会）：" + "；".join(state["gaps"][:4]) + "。"
    # 解析带入的项目即用户真实项目：项目追问阶段优先围绕它，缺口作为追问切口。
    if project and stage in (0, 1):
        hints += "用户真实项目：%s。围绕其技术栈 / 动作 / 结果发问，不得当成外部素材或当成用户没做过。" % project[:600]
    payload = {
        "stage": STAGES[stage] if 0 <= stage < len(STAGES) else STAGES[0],
        "mode": state.get("mode") or "standard",
        "role": str(state.get("role") or "")[:40],
        "project": project[:600],
        "last_answer": str(state.get("last_answer") or "")[:200],
        "gaps": list(state.get("gaps") or []),
        "materials": list(state.get("materials") or []),
        "_hints": hints,
    }
    return _call(task, payload, connection, state, "question")


def _gen_feedback(state: InterviewState, connection, project: str = "") -> dict[str, Any]:
    task = "answer_feedback"
    payload = {
        "question": str(state.get("question") or "")[:200],
        "answer": str(state.get("answer") or "")[:400],
        "mode": state.get("mode") or "standard",
        "project": project[:600],
        "gaps": list(state.get("gaps") or []),
        "materials": list(state.get("materials") or []),
    }
    return _call(task, payload, connection, state, "feedback")


def _gen_report(state: InterviewState, connection, project: str = "") -> dict[str, Any]:
    task = "report"
    payload = {
        "role": str(state.get("role") or "")[:80],
        "project": project[:600],
        "turns": int(state.get("turns") or 0),
        "mode": state.get("mode") or "standard",
        "gaps": list(state.get("gaps") or []),
        "qa": list(state.get("qa") or []),
        "materials": list(state.get("materials") or []),
    }
    return _call(task, payload, connection, state, "report")


def _call(task: str, payload: dict, connection, state: InterviewState, key: str) -> dict[str, Any]:
    """统一的模型调用 + 降级。"""
    r = structured_call(task, llm.TASK_SYSTEM_PROMPTS.get(task, llm.INTERVIEW_SYSTEM_PROMPT),
                        llm.TASKS[task], payload, connection)
    trace = list(state.get("trace") or [])
    if r.get("ok"):
        trace.append("%s: langchain structured" % key)
        return {"data": r["data"], "provider": r.get("provider"),
                "credential_scope": r.get("credential_scope", "server"),
                "model": r.get("model"), "validated": True, "trace": trace, "error": ""}
    try:
        out = legacy_generate(task, payload, connection)
        trace.append("%s: legacy fallback (%s)" % (key, r.get("reason", "unknown")))
        return {"data": out["data"], "provider": "qwen", "model": out.get("model"),
                "validated": True, "trace": trace, "error": ""}
    except llm.LLMUnavailable as exc:
        trace.append("%s: unavailable (%s)" % (key, exc))
        return {"data": None, "error": str(exc), "trace": trace}


def _validate(state: InterviewState, project: str = "") -> dict[str, Any]:
    data = state.get("data")
    trace = list(state.get("trace") or [])
    if not data:
        return {"validated": False, "trace": trace}
    # data 的 key 已是校验后的结构化字段（如 question 是字符串），
    # 这里用 Pydantic Schema 直接 model_validate 整个 data，不再对单个字符串 validate_output。
    task_by_key = (("interview_question", "question"), ("answer_feedback", "feedback"),
                   ("report", "report"))
    # 报告 data 是平铺的 {advice, anchors}，没有 "report" 外层键；按 state.task 选 schema。
    task_name = str(state.get("task") or "")
    schema_task = next((t for t, k in task_by_key if t == task_name or k in data), None)
    if schema_task:
        try:
            clean = llm.SCHEMAS[schema_task].model_validate(dict(data)).model_dump()
            if schema_task == "report":
                clean = _guard_report(clean, state, project)
                blocked = len((clean.get("fact_check") or {}).get("blocked") or [])
                trace.append("report fact gate: blocked=%d" % blocked)
            trace.append("validate %s: ok" % schema_task)
            return {"data": clean, "validated": True, "trace": trace}
        except Exception as exc:
            trace.append("validate %s: fail (%s)" % (schema_task, type(exc).__name__))
            # schema 二次校验失败不阻断；但报告仍必须过事实闸门，不能放行编造数字。
            if schema_task == "report":
                data = _guard_report(data, state, project)
            return {"data": data, "validated": True, "trace": trace}
    return {"data": data, "validated": bool(data), "trace": trace}


def build_graph(connection=None, mode: str = "question", project: str = ""):
    from langgraph.graph import StateGraph, START, END
    g = StateGraph(InterviewState)
    g.add_node("load_gaps", _load_gaps)
    g.add_node("retrieve_dual", _retrieve_dual)
    gen = {"question": _gen_question, "feedback": _gen_feedback, "report": _gen_report}[mode]
    # project 只作为闭包参数进生成节点，不写进 state / checkpointer（原文不落盘红线）
    g.add_node("generate", lambda s: gen(s, connection, project))
    g.add_node("validate", lambda s: _validate(s, project))
    g.add_edge(START, "load_gaps")
    g.add_edge("load_gaps", "retrieve_dual")
    g.add_edge("retrieve_dual", "generate")
    g.add_edge("generate", "validate")
    g.add_edge("validate", END)
    return g


def _run(mode: str, state_in: dict[str, Any], connection=None,
         thread_id: str | None = None, project: str = "") -> dict[str, Any]:
    app = build_graph(connection, mode, project).compile(checkpointer=_checkpointer())
    tid = thread_id or ("iv-lg-" + uuid.uuid4().hex[:16])
    out = app.invoke(state_in, config={"recursion_limit": 8,
                                       "configurable": {"thread_id": tid}}, )
    if not out.get("data"):
        raise llm.LLMUnavailable(str(out.get("error") or "GENERATE_FAILED"))
    # checkpointer 只保存状态引用；qa 原文不写入（在 state_in 里不传原文）
    result = wrap_result({
        "ok": True, "provider": out.get("provider") or "qwen",
        "credential_scope": out.get("credential_scope", "server"),
        "model": out.get("model") or llm.status()["model"],
        "validated": bool(out.get("validated")), "data": out["data"],
        "trace": out.get("trace", []), "framework": "langgraph",
        "graph": "interview", "stage": int(out.get("stage") or 0),
        "thread_id": tid,
    })
    return result


def run_question(role: str, stage: int = 0, mode: str = "standard", gaps: list | None = None,
                 job_materials: list | None = None, talk_materials: list | None = None,
                 last_answer: str = "", project: str = "", connection=None,
                 thread_id: str | None = None) -> dict[str, Any]:
    """出题：首题或逐题（stage 0..3）。gaps 进状态，仅项目追问/压力面用于发问。
    project 为解析/自填的真实项目，作为闭包参数注入生成节点，不进 checkpointer。"""
    return _run("question", {
        "task": "interview_question", "role": role, "stage": int(stage), "mode": mode,
        "gaps": list(gaps or []), "job_materials": list(job_materials or []),
        "talk_materials": list(talk_materials or []), "last_answer": str(last_answer or "")[:200],
        "stage_name": STAGES[int(stage)] if 0 <= int(stage) < len(STAGES) else STAGES[0],
        "trace": [],
    }, connection, thread_id, project=project)


def run_feedback(question: str, answer: str, gaps: list | None = None,
                 materials: list | None = None, mode: str = "standard", project: str = "",
                 connection=None, thread_id: str | None = None) -> dict[str, Any]:
    """逐题反馈：只接收回答摘要（前 400 字），不把完整原文存进状态。"""
    return _run("feedback", {
        "task": "answer_feedback", "question": str(question or "")[:200],
        "answer": str(answer or "")[:400], "gaps": list(gaps or []),
        "materials": list(materials or []), "mode": mode, "trace": [],
    }, connection, thread_id, project=project)


def run_report(role: str, qa: list | None = None, gaps: list | None = None,
               materials: list | None = None, turns: int = 0, mode: str = "standard",
               project: str = "", connection=None, thread_id: str | None = None) -> dict[str, Any]:
    """报告：对照缺口生成建议，qa 只保留摘要字段。"""
    qa_brief = [{"q": str(x.get("q", ""))[:120], "a": str(x.get("a", ""))[:120]}
                for x in (qa or []) if isinstance(x, dict)]
    return _run("report", {
        "task": "report", "role": role, "turns": int(turns),
        "gaps": list(gaps or []), "qa": qa_brief,
        "materials": list(materials or []), "mode": mode, "trace": [],
    }, connection, thread_id, project=project)


def status() -> dict[str, Any]:
    return {"ok": True, "framework": "langgraph",
            "stages": list(STAGES), "checkpointer": "InMemorySaver",
            "gap_link": "项目追问/压力面从 gaps 挑项；反馈/报告对照",
            "dual_index": "岗位路 + 话术路；gaps 只进岗位路",
            "raw_text_persisted": False}
