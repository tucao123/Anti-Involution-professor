#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一分发：把 /api/llm 的 (task, payload) 映射到对应图入口。

路由层只调用 run(task, payload, connection)；任何图内部异常都在此降级到 legacy，
保证「图失败不影响主流程」（方案红线：外部依赖不可用主流程不断）。
"""
from __future__ import annotations

from typing import Any

import llm

from . import framework
from .fallback import legacy_generate


def run(task: str, payload: dict[str, Any], connection: dict[str, Any] | None = None,
        sub: str | None = None, thread_id: str | None = None) -> dict[str, Any]:
    """按框架开关分发。返回与 llm_route 同形状结果；异常向上抛 LLMUnavailable 由路由转码。

    sub 为登录用户身份标识，仅用于画像回写；画像失败不得影响生成主链路。
    thread_id 为会话级续跑标识：由路由透传，仅用于同一面试/辅导链路的检查点续跑，
    不写库、不落盘、不进入画像。
    """
    if framework() != "langgraph":
        return _legacy_with_scores(task, payload, connection)
    try:
        return _graph_run(task, payload, connection, sub, thread_id)
    except llm.LLMUnavailable:
        raise  # 明确的合规/不可用错误，交路由返回对应错误码
    except Exception:
        # 图编排自身异常（状态/schema/端点不兼容）→ 静默降级 legacy，主流程不断
        return _legacy_with_scores(task, payload, connection)


def _legacy_with_scores(task: str, payload: dict[str, Any],
                        connection: dict[str, Any] | None) -> dict[str, Any]:
    """离线/降级路径也补齐四维打分契约，避免前端在两种框架下拿到不同形状。"""
    result = legacy_generate(task, payload, connection)
    if task == "answer_feedback" and result.get("data"):
        from .interview_graph import _ensure_scores
        result["data"] = _ensure_scores(result["data"], dict(payload or {}))
    if task == "report":
        from .interview_graph import summarize_scores
        data = dict(result.get("data") or {})
        data["score_summary"] = summarize_scores((payload or {}).get("qa") or [])
        result["data"] = data
    return result


def _graph_run(task: str, payload: dict[str, Any], connection, sub: str | None = None,
               thread_id: str | None = None) -> dict[str, Any]:
    p = dict(payload or {})
    if task == "insight":
        from .insight_graph import run as graph_run
        result = graph_run(p, connection)
        _profile_insight(sub, p, result)
        return result
    if task == "coach":
        from .coach_graph import run as graph_run
        return graph_run(
            message=p.get("message") or p.get("intent") or "",
            career_context=p.get("career_context") or "",
            materials=p.get("materials") or [],
            history=p.get("history") or [],
            connection=connection,
            app_context=p.get("app_context") or {},
            project=p.get("project") or "",
            docs=p.get("docs") or [],
            thread_id=thread_id,
        )
    if task == "learning_path":
        from .learning_graph import run as graph_run
        return graph_run(
            gaps=p.get("gaps") or [], role=p.get("role") or "",
            career_context=p.get("career_context") or "",
            materials=p.get("materials") or [], connection=connection,
        )
    if task == "interview_question":
        from .interview_graph import run_question
        stage = _stage_index(p.get("stage"))
        mats = p.get("materials") or []
        return run_question(
            role=p.get("role") or "", stage=stage,
            mode="pressure" if p.get("mode") == "pressure" else "standard",
            gaps=p.get("gaps") or [],
            job_materials=[m for m in mats if m.get("kind") != "interview_talk"],
            talk_materials=[m for m in mats if m.get("kind") == "interview_talk"],
            last_answer=p.get("last_answer") or "",
            project=p.get("project") or "",
            connection=connection,
            thread_id=thread_id,
        )
    if task == "answer_feedback":
        from .interview_graph import run_feedback, STAGES
        stage_name = p.get("stage_name") or STAGES[_stage_index(p.get("stage"))]
        result = run_feedback(
            question=p.get("question") or "", answer=p.get("answer") or "",
            gaps=p.get("gaps") or [], materials=p.get("materials") or [],
            mode="pressure" if p.get("mode") == "pressure" else "standard",
            project=p.get("project") or "", stage_name=stage_name,
            connection=connection, thread_id=thread_id,
        )
        _profile_feedback(sub, p, result)
        return result
    if task == "report":
        from .interview_graph import run_report, STAGES
        stage_name = p.get("stage_name") or STAGES[_stage_index(p.get("stage"))]
        result = run_report(
            role=p.get("role") or "", qa=p.get("qa") or p.get("turns_qa") or [],
            gaps=p.get("gaps") or [], materials=p.get("materials") or [],
            turns=p.get("turns") or 0,
            mode="pressure" if p.get("mode") == "pressure" else "standard",
            project=p.get("project") or "", stage_name=stage_name,
            connection=connection, thread_id=thread_id,
        )
        _profile_report(sub, p, result)
        return result
    # 未知任务走 legacy（保持原有 UNKNOWN_TASK 错误语义）
    return legacy_generate(task, p, connection)


def _profile_insight(sub: str | None, payload: dict[str, Any], result: dict[str, Any]) -> None:
    """洞察完成 → 画像增量更新（目标岗位 / 技能基线 / 历史差距）。失败不影响主链路。"""
    if not sub:
        return
    try:
        import user_profile
        data = result.get("data") or {}
        gaps = [str(x) for x in (data.get("focus") or []) if str(x).strip()][:8]
        skills = payload.get("skills") or []
        if isinstance(skills, str):
            import re
            skills = [s for s in re.split(r"[,，、]", skills) if s.strip()]
        user_profile.update_from_insight(
            sub, role=str(payload.get("target_role") or "")[:80],
            skills=[str(s)[:40] for s in (skills or [])][:12], gaps=gaps)
    except Exception:
        pass


def _profile_feedback(sub: str | None, payload: dict[str, Any], result: dict[str, Any]) -> None:
    """逐题反馈回流：把薄弱项写进画像掌握度（摘要，非回答原文）。"""
    if not sub:
        return
    try:
        import user_profile
        data = result.get("data") or {}
        feedback = str(data.get("feedback") or "")
        skill = str(payload.get("question") or "")[:40] or "本轮回答"
        user_profile.update_from_interview(sub, feedback=feedback, skill=skill)
    except Exception:
        pass


def _profile_report(sub: str | None, payload: dict[str, Any], result: dict[str, Any]) -> None:
    """面试报告回流：建议文本 + gaps 写入画像，供下次学习路径校准起点。"""
    if not sub:
        return
    try:
        import user_profile
        data = result.get("data") or {}
        advice = "；".join(str(x) for x in (data.get("advice") or [])[:3])[:120]
        user_profile.update_from_interview(
            sub, feedback=advice, gaps=payload.get("gaps") or [], skill="面试报告")
    except Exception:
        pass


_STAGE_NAMES = ("自我介绍", "项目追问", "压力面", "反问")


def _stage_index(stage: Any) -> int:
    if isinstance(stage, int):
        return max(0, min(3, stage))
    if isinstance(stage, str):
        if stage in _STAGE_NAMES:
            return _STAGE_NAMES.index(stage)
        if stage.isdigit():
            return max(0, min(3, int(stage)))
    return 0
