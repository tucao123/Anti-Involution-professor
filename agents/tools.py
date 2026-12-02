#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图工具层：@tool 封装现有检索 / 闸门 / 校验 / 审计，保持合规红线。

每个工具都只做薄封装，内部实现仍是已验证的 hybrid / llm / privacy，
不重写检索逻辑、不新增落盘、不放宽外发策略。
"""
from __future__ import annotations

from typing import Any

from langchain_core.tools import tool

import hybrid
import llm
import privacy


@tool("retrieve_job")
def retrieve_job(target_role: str, skills: str = "", scene: str = "coach",
                 focus: str = "", materials_json: str = "") -> dict[str, Any]:
    """检索 D 级公开岗位样本索引。仅传岗位字段，不写库、不落盘、不进画像。

    materials_json 为前端已完成检索时传入的证据（JSON 字符串），避免重复检索；
    为空时才现场调用 hybrid。scene 取 insight / coach。
    """
    import json
    if materials_json:
        try:
            mats = json.loads(materials_json)
            if isinstance(mats, list):
                return {"ok": True, "materials": mats, "source": "frontend-context", "count": len(mats)}
        except (ValueError, TypeError):
            pass
    payload = {"target_role": target_role, "skills": skills, "experience": focus}
    try:
        if scene == "insight":
            result = hybrid.for_insight(payload, top_k=4)
        else:
            result = hybrid.for_expert(payload, top_k=4, focus=focus, scene=scene)
        result = dict(result or {})
        result["source"] = "hybrid"
        return result
    except Exception:
        return {"ok": True, "materials": [], "count": 0, "source": "degraded",
                "disclaimer": "检索暂不可用；用户字段未入库未落盘。"}


@tool("retrieve_interview")
def retrieve_interview(target_role: str, focus: str = "", stage: str = "",
                       mode: str = "standard", gaps_json: str = "", materials_json: str = "",
                       job_json: str = "", talk_json: str = "",
                       strict_talk: bool = False) -> dict[str, Any]:
    """双索引检索：岗位路 + 面试话术路；gaps 只进岗位路（保留话术隔离）。

    前端已分别检索好两路时通过 job_json / talk_json 传入，图内不再重复查库。
    """
    import json
    def _load(s: str) -> list:
        if not s:
            return []
        try:
            v = json.loads(s)
            return v if isinstance(v, list) else []
        except (ValueError, TypeError):
            return []

    job = _load(job_json)
    talk = _load(talk_json)
    gaps = _load(gaps_json)
    if job or talk:
        return {"ok": True, "job_materials": job, "talk_materials": talk,
                "materials": job + talk, "count": len(job) + len(talk), "source": "frontend-context"}
    mats = _load(materials_json)
    if mats and not gaps:
        return {"ok": True, "job_materials": mats, "talk_materials": [],
                "materials": mats, "count": len(mats), "source": "frontend-context"}
    payload = {"target_role": target_role, "experience": focus}
    try:
        result = hybrid.for_interview(payload, top_k=4, focus=focus, stage=stage,
                                      mode=mode, gaps=gaps, strict_talk=strict_talk)
        result = dict(result or {})
        result["source"] = "hybrid"
        return result
    except Exception:
        return {"ok": True, "job_materials": [], "talk_materials": [], "materials": [],
                "count": 0, "source": "degraded",
                "disclaimer": "检索暂不可用；用户字段未入库未落盘。"}


@tool("check_outbound")
def check_outbound(payload_json: str) -> dict[str, Any]:
    """任何外发前必经：PII 正则 + C 级用户原文字段拦截。命中即 refuse。"""
    import json
    try:
        payload = json.loads(payload_json)
    except (ValueError, TypeError):
        return {"safe": False, "code": "BAD_PAYLOAD"}
    try:
        llm.assert_outbound_safe(payload)
        return {"safe": True}
    except llm.LLMUnavailable as exc:
        return {"safe": False, "code": str(exc)}


@tool("validate_structured")
def validate_structured(task: str, raw_json: str) -> dict[str, Any]:
    """复用 llm.SCHEMAS 的 Pydantic 校验；不合格返回 ok=false，由节点降级。"""
    import json
    try:
        raw = json.loads(raw_json)
    except (ValueError, TypeError):
        return {"ok": False, "error": "NOT_JSON"}
    try:
        data = llm.validate_output(task, raw)
        return {"ok": True, "data": data}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


@tool("audit_event")
def audit_event(event: str, detail: str = "") -> dict[str, Any]:
    """只写摘要到审计哈希链，绝不写原文。"""
    try:
        privacy.audit(event, detail=detail[:200])
        return {"ok": True}
    except Exception:
        return {"ok": False}


TOOLS = [retrieve_job, retrieve_interview, check_outbound, validate_structured, audit_event]
