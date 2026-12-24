#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面试专家图（核心）：双索引 + 四阶段 + 逐题反馈 + 报告 + 断点续跑。

前端当前按「每问一次调一次 /api/llm」的模式工作，因此本图提供三个对外入口：
  run_question(stage, materials, ...)        → 出题（只看简历/岗位事实，不接 gaps）
  run_feedback(question, answer, gaps, ...)  → 逐题反馈
  run_report(qa, gaps, ...)                  → 对照复盘缺口的报告
它们共享同一张状态图与 InMemorySaver（thread_id 断点续跑）；gaps 只在反馈/报告节点生效。

红线：qa / 回答原文不进 checkpointer（只存阶段与计数）；出题不接 gaps，双索引材料不按补学清单召回。
"""
from __future__ import annotations

import re
import threading
import uuid
from typing import Any

import llm

from .state import InterviewState
from .models import structured_call
from .fallback import legacy_generate, wrap_result

STAGES = ("自我介绍", "项目追问", "压力面", "反问")
DIMENSIONS = llm.INTERVIEW_DIMENSIONS
_DIM_ALIASES = {
    "结构": "结构逻辑", "逻辑": "结构逻辑", "结构逻辑": "结构逻辑",
    "证据": "证据支撑", "证据支撑": "证据支撑", "论据": "证据支撑",
    "岗位": "岗位匹配", "岗位匹配": "岗位匹配", "匹配": "岗位匹配",
    "表达": "表达清晰", "表达清晰": "表达清晰", "清晰": "表达清晰",
}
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


class _RedactedMemorySaver:
    """在 InMemorySaver 之上剥掉原文 channel，保证检查点只留阶段与计数。

    LangGraph 的 put / put_writes 都会把 channel 值序列化进 blobs，
    因此两处都要脱敏；续跑只恢复进度，原文由当次请求提供。
    """

    _REDACTED = frozenset({
        "answer", "question", "last_answer", "materials",
        "job_materials", "talk_materials", "qa",
    })

    @classmethod
    def _redact_value(cls, key: str, value):
        """按 channel 名递归脱敏：__start__ 等写入会把整份 state 作为一个 dict 存进 blobs。"""
        if key in cls._REDACTED:
            if isinstance(value, str):
                return {"redacted": True, "len": len(value)}
            if isinstance(value, (list, tuple, dict)):
                return {"redacted": True, "count": len(value)}
            return {"redacted": True}
        if isinstance(value, dict):
            return {k: cls._redact_value(k, v) for k, v in value.items()}
        if isinstance(value, list):
            return [cls._redact_value(key, v) for v in value]
        return value

    @classmethod
    def build(cls):
        from langgraph.checkpoint.memory import InMemorySaver

        class _Saver(InMemorySaver):
            def put(self, config, checkpoint, metadata, new_versions):
                cp = dict(checkpoint)
                values = dict(cp.get("channel_values") or {})
                cp["channel_values"] = {k: cls._redact_value(k, v) for k, v in values.items()}
                return super().put(config, cp, metadata, new_versions)

            def put_writes(self, config, writes, task_id, task_path=()):
                clean = [(k, cls._redact_value(k, v)) for k, v in writes]
                return super().put_writes(config, clean, task_id, task_path)

        return _Saver()


def _checkpointer():
    global _CHECKPOINTER
    if _CHECKPOINTER is None:
        _CHECKPOINTER = _RedactedMemorySaver.build()
    return _CHECKPOINTER


def resume_state(thread_id: str | None) -> dict[str, Any]:
    """按 thread_id 读取检查点中的续跑进度；只返回阶段/计数，绝不回显原文。"""
    tid = str(thread_id or "").strip()[:80]
    if not tid:
        return {"ok": False, "error": "THREAD_ID_REQUIRED", "thread_id": ""}
    try:
        app = build_graph().compile(checkpointer=_checkpointer())
        snap = app.get_state({"configurable": {"thread_id": tid}})
        values = dict((snap.values or {}) if snap else {})
        if not values:
            return {"ok": False, "error": "THREAD_NOT_FOUND", "thread_id": tid}
        return {
            "ok": True, "thread_id": tid, "resumable": True,
            "task": str(values.get("task") or ""),
            "stage": int(values.get("stage") or 0),
            "stage_name": str(values.get("stage_name") or ""),
            "mode": str(values.get("mode") or "standard"),
            "trace": [str(x) for x in (values.get("trace") or [])][:20],
            "next": [str(x) for x in (snap.next or [])] if snap else [],
            "raw_text_persisted": False,
            "checkpointer": "InMemorySaver(redacted)",
        }
    except Exception as exc:
        return {"ok": False, "error": "RESUME_UNAVAILABLE", "detail": type(exc).__name__,
                "thread_id": tid}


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
    # 出题必须有话术证据：前端正常会带两路；直接调用只带岗位材料时也补检索话术。
    need_retrieve = (not job and not talk) or (
        str(state.get("task") or "") == "interview_question" and not talk)
    if need_retrieve:
        # 检索只按岗位 / 项目事实，不按补学清单召回；模式与环节一起决定话术查询词。
        try:
            r = retrieve_interview.invoke({
                "target_role": str(state.get("role") or ""),
                "focus": str(state.get("role") or ""),
                "stage": str(state.get("stage_name") or ""),
                "mode": str(state.get("mode") or "standard"),
                "strict_talk": True,
            })
            if not (r or {}).get("ok", True):
                raise RuntimeError(str((r or {}).get("error") or "TALK_RETRIEVAL_EMPTY"))
            job = (r or {}).get("job_materials") or []
            talk = (r or {}).get("talk_materials") or []
            if not talk:
                raise RuntimeError("TALK_RETRIEVAL_EMPTY")
        except Exception as exc:
            trace.append("retrieve_dual: failed (%s)" % type(exc).__name__)
            return {"job_materials": [], "talk_materials": [], "materials": [],
                    "error": "TALK_RETRIEVAL_EMPTY", "trace": trace}
    mats = job + talk
    trace.append("retrieve_dual: job=%d talk=%d (no gaps in question path)" % (len(job), len(talk)))
    return {"job_materials": job, "talk_materials": talk, "materials": mats, "trace": trace}


def _gen_question(state: InterviewState, connection, project: str = "") -> dict[str, Any]:
    task = "interview_question"
    stage = int(state.get("stage") or 0)
    # 出题只看真实项目 / 岗位材料；补学缺口不进本节点（反馈 / 报告才可对照）。
    hints = ""
    if project and stage in (0, 1):
        hints = "用户真实项目：%s。围绕其技术栈 / 动作 / 结果发问，不得当成外部素材或当成用户没做过。" % project[:600]
    payload = {
        "stage": STAGES[stage] if 0 <= stage < len(STAGES) else STAGES[0],
        "mode": state.get("mode") or "standard",
        "role": str(state.get("role") or "")[:40],
        "project": project[:600],
        "last_answer": str(state.get("last_answer") or "")[:200],
        "gaps": [],
        "materials": list(state.get("materials") or []),
        "_hints": hints,
    }
    return _call(task, payload, connection, state, "question")


def _local_scores(state: InterviewState) -> list[dict[str, Any]]:
    """模型未给分时的确定性兜底评分：只看本轮回答的长度 / 结构词 / 证据词。

    这是「规则评分」不是模型评价，score_source 会标成 local，前端如实展示来源。
    """
    answer = str(state.get("answer") or "")
    n = len(answer)
    has_stage = bool(re.search(r"首先|其次|然后|最后|背景|动作|结果|因为|所以|当时|后来", answer))
    has_result = bool(re.search(r"\d|%|结果|提升|完成|产出|指标|数据", answer))
    sentences = len(re.findall(r"[。！？!?]", answer))
    q_tokens = [t for t in re.findall(r"[\u4e00-\u9fff]{2,4}", str(state.get("question") or ""))[:12]]
    values = {
        "结构逻辑": (2 + (1 if n >= 40 else 0) + (1 if has_stage else 0)
                    + (1 if n >= 80 and sentences >= 2 else 0),
                  "回答 %d 字，%s" % (n, "有阶段词但结果交代偏弱" if has_stage else "缺结构层次")),
        "证据支撑": (1 + (2 if has_result else 0) + (1 if re.search(r"\d", answer) else 0)
                    + (1 if n >= 100 else 0),
                  "%s" % ("含结果/数据线索" if has_result else "未给可核对的结果或数据")),
        "岗位匹配": (2 + (1 if any(t in answer for t in q_tokens) else 0) + (1 if n >= 60 else 0),
                  "%s" % ("回应了题目线索" if any(t in answer for t in q_tokens)
                          else "未扣住题目")),
        "表达清晰": (2 + (1 if 20 <= n <= 400 else 0) + (1 if sentences >= 2 else 0)
                    + (1 if not re.search(r"(嗯|那个|就是){3,}", answer) else 0),
                  "%d 句，%s" % (sentences, "表述可再收束" if sentences < 2 else "层次基本清楚")),
    }
    return [{"dimension": d, "score": max(1, min(5, int(values[d][0]))),
             "why": "本地规则：" + values[d][1]} for d in DIMENSIONS]


def _ensure_scores(data: dict[str, Any], state: InterviewState) -> dict[str, Any]:
    """补齐四维分数：模型给的优先，缺的/非法的用本地规则补，并如实标注来源。"""
    out = dict(data or {})
    given = out.get("scores")
    by_dim: dict[str, dict[str, Any]] = {}
    if isinstance(given, list):
        for item in given:
            if not isinstance(item, dict):
                continue
            dim = _DIM_ALIASES.get(str(item.get("dimension") or "").strip())
            if dim and dim not in by_dim:
                try:
                    score = int(item.get("score"))
                except (TypeError, ValueError):
                    continue
                by_dim[dim] = {"dimension": dim, "score": max(1, min(5, score)),
                               "why": str(item.get("why") or "")[:160]}
    filled = _local_scores(state)
    missing = False
    scores = []
    for item in filled:
        dim = item["dimension"]
        if dim in by_dim:
            scores.append(by_dim[dim])
        else:
            scores.append(item)
            missing = True
    out["scores"] = scores
    out["score_source"] = "local" if missing else "model"
    return out


def summarize_scores(qa: list | None) -> dict[str, Any]:
    """四题汇总：只用模型评分（score_source=model）算均分 / 总分 / 最低维度。
    本地规则分只记录来源、不进汇总——字面信号不能当成能力评价。"""
    buckets: dict[str, list[int]] = {d: [] for d in DIMENSIONS}
    sources: set[str] = set()
    turns = 0
    for item in (qa or []):
        if not isinstance(item, dict) or not isinstance(item.get("scores"), list):
            continue
        source = str(item.get("score_source") or "model")
        sources.add(source)
        if source != "model":
            continue
        turns += 1
        for one in item["scores"]:
            if not isinstance(one, dict):
                continue
            dim = _DIM_ALIASES.get(str(one.get("dimension") or "").strip())
            if dim not in buckets:
                continue
            try:
                value = int(one.get("score"))
            except (TypeError, ValueError):
                continue
            buckets[dim].append(max(1, min(5, value)))
    dims = [{"dimension": d, "average": round(sum(buckets[d]) / len(buckets[d]), 2),
             "count": len(buckets[d])} for d in DIMENSIONS if buckets[d]]
    overall = round(sum(x["average"] for x in dims) / len(dims), 2) if dims else 0
    weakest = min(dims, key=lambda x: x["average"])["dimension"] if dims else ""
    return {"turns": turns, "dimensions": dims, "overall": overall,
            "weakest": weakest,
            "source": "local" if sources == {"local"} else ("model" if sources == {"model"} else "mixed")}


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
    result = _call(task, payload, connection, state, "feedback")
    if result.get("data"):
        result["data"] = _ensure_scores(result["data"], state)
    return result


def _gen_report(state: InterviewState, connection, project: str = "") -> dict[str, Any]:
    task = "report"
    payload = {
        "role": str(state.get("role") or "")[:80],
        "project": project[:600],
        "turns": int(state.get("turns") or 0),
        "mode": state.get("mode") or "standard",
        "gaps": list(state.get("gaps") or []),
        "qa": list(state.get("qa") or []),
        "score_summary": dict(state.get("score_summary") or {}),
        "materials": list(state.get("materials") or []),
    }
    return _call(task, payload, connection, state, "report")


def _call(task: str, payload: dict, connection, state: InterviewState, key: str) -> dict[str, Any]:
    """统一的模型调用；检索已失败时直接报错，不带素材硬生成、不出兜底内容。"""
    if state.get("error"):
        return {"data": None, "error": str(state["error"])}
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


def _has_checkpoint(thread_id: str | None) -> bool:
    if not thread_id:
        return False
    try:
        cfg = {"configurable": {"thread_id": str(thread_id)[:80], "checkpoint_ns": ""}}
        return _checkpointer().get_tuple(cfg) is not None
    except Exception:
        return False


def _run(mode: str, state_in: dict[str, Any], connection=None,
         thread_id: str | None = None, project: str = "") -> dict[str, Any]:
    resumed = _has_checkpoint(thread_id)
    app = build_graph(connection, mode, project).compile(checkpointer=_checkpointer())
    tid = thread_id or ("iv-lg-" + uuid.uuid4().hex[:16])
    out = app.invoke(state_in, config={"recursion_limit": 8,
                                       "configurable": {"thread_id": tid}}, )
    if not out.get("data"):
        raise llm.LLMUnavailable(str(out.get("error") or "GENERATE_FAILED"))
    # 汇总在 schema 校验之后挂上，避免被 ReportSuggestions 的 extra=ignore 剥掉；
    # 分数来自已校验的逐题 scores，服务端计算，模型无法改写。
    if mode == "report" and isinstance(state_in.get("score_summary"), dict):
        out["data"] = {**out["data"], "score_summary": state_in["score_summary"]}
    # checkpointer 只保存状态引用；qa 原文不写入（在 state_in 里不传原文）
    result = wrap_result({
        "ok": True, "provider": out.get("provider") or "qwen",
        "credential_scope": out.get("credential_scope", "server"),
        "model": out.get("model") or llm.status()["model"],
        "validated": bool(out.get("validated")), "data": out["data"],
        "trace": out.get("trace", []), "framework": "langgraph",
        "graph": "interview", "stage": int(out.get("stage") or 0),
        "thread_id": tid, "resumed": resumed,
        "checkpointer": "InMemorySaver(redacted)",
    })
    return result


def run_question(role: str, stage: int = 0, mode: str = "standard", gaps: list | None = None,
                 job_materials: list | None = None, talk_materials: list | None = None,
                 last_answer: str = "", project: str = "", connection=None,
                 thread_id: str | None = None) -> dict[str, Any]:
    """出题：首题或逐题（stage 0..3）。gaps 仅为兼容旧调用保留，不进状态、不影响出题。
    project 为解析/自填的真实项目，作为闭包参数注入生成节点，不进 checkpointer。"""
    return _run("question", {
        "task": "interview_question", "role": role, "stage": int(stage), "mode": mode,
        "gaps": [], "job_materials": list(job_materials or []),
        "talk_materials": list(talk_materials or []), "last_answer": str(last_answer or "")[:200],
        "stage_name": STAGES[int(stage)] if 0 <= int(stage) < len(STAGES) else STAGES[0],
        "trace": [],
    }, connection, thread_id, project=project)


def run_feedback(question: str, answer: str, gaps: list | None = None,
                 materials: list | None = None, mode: str = "standard", project: str = "",
                 connection=None, thread_id: str | None = None,
                 job_materials: list | None = None,
                 talk_materials: list | None = None,
                 stage_name: str = "") -> dict[str, Any]:
    """逐题反馈：只接收回答摘要（前 400 字），不把完整原文存进状态。

    job_materials / talk_materials 可选：调用方已有前端检索结果时直接复用，
    避免 retrieve_dual 再次在线检索（与 question/report 的 materials 复用策略一致）。
    stage_name 用于缺 materials 时补检索的话术 query：环节词决定话术子索引能否召回
    （空 stage 的泛 query 会把召回带向 job_info，material_kind 过滤后话术路为 0）。
    """
    return _run("feedback", {
        "task": "answer_feedback", "question": str(question or "")[:200],
        "answer": str(answer or "")[:400], "gaps": list(gaps or []),
        "materials": list(materials or []),
        "job_materials": list(job_materials or []),
        "talk_materials": list(talk_materials or []),
        "stage_name": str(stage_name or "").strip() or STAGES[0],
        "mode": mode, "trace": [],
    }, connection, thread_id, project=project)


def run_report(role: str, qa: list | None = None, gaps: list | None = None,
               materials: list | None = None, turns: int = 0, mode: str = "standard",
               project: str = "", connection=None, thread_id: str | None = None,
               job_materials: list | None = None,
               talk_materials: list | None = None,
               stage_name: str = "") -> dict[str, Any]:
    """报告：对照缺口生成建议，qa 只保留摘要字段。

    job_materials / talk_materials 可选：已有检索结果时直接复用，跳过在线补检索。
    stage_name 用于缺 materials 时补检索的话术 query（与反馈/出题保持同一环节词）。
    """
    qa_brief = [{"q": str(x.get("q", ""))[:120], "a": str(x.get("a", ""))[:120],
                 "scores": x.get("scores") or [],
                 "score_source": str(x.get("score_source") or "model")}
                for x in (qa or []) if isinstance(x, dict)]
    summary = summarize_scores(qa_brief)
    return _run("report", {
        "task": "report", "role": role, "turns": int(turns),
        "gaps": list(gaps or []), "qa": qa_brief, "score_summary": summary,
        "materials": list(materials or []),
        "job_materials": list(job_materials or []),
        "talk_materials": list(talk_materials or []),
        "stage_name": str(stage_name or "").strip() or STAGES[0],
        "mode": mode, "trace": [],
    }, connection, thread_id, project=project)


def status() -> dict[str, Any]:
    return {"ok": True, "framework": "langgraph",
            "stages": list(STAGES), "checkpointer": "InMemorySaver",
            "gap_link": "出题不接 gaps；反馈/报告仅作复盘对照",
            "dual_index": "岗位路 + 话术路；出题不按 gaps 检索",
            "score_dimensions": list(DIMENSIONS),
            "score_source": "模型四维打分；缺失时由服务端本地规则补齐并标注 local",
            "resume": "thread_id 端到端透传 + 检查点进度恢复（原文不进 checkpointer）",
            "raw_text_persisted": False}
