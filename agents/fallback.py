#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""降级层：LangGraph/LangChain 不可用或结构化输出失败时，回退到现有稳定链路。

- LLM 调用失败 → llm.generate（手搓 urllib，JSON mode 失败自动重试文本解析）
- 检索失败 → 现有 hybrid 的本地降级 / 前端已检索的 materials
- 必返回与 llm_route 相同形状，保证前端零改动。
"""
from __future__ import annotations

from typing import Any

import llm


def legacy_generate(task: str, payload: dict[str, Any],
                    connection: dict[str, Any] | None = None) -> dict[str, Any]:
    """调用现有 llm.generate + validate_output，返回统一结构。

    失败抛 llm.LLMUnavailable，由路由层转成相应错误码（与旧行为一致）。
    """
    raw = llm.generate(task, payload, connection=connection)
    data = llm.validate_output(task, raw)
    cred_scope = "user" if connection else "server"
    return {
        "ok": True,
        "provider": (connection or {}).get("provider", "qwen") if connection else "qwen",
        "credential_scope": cred_scope,
        "model": (connection or {}).get("model") or llm.status()["model"],
        "validated": True,
        "data": data,
        "framework": "legacy",
    }


def wrap_result(result: dict[str, Any], framework: str = "langgraph") -> dict[str, Any]:
    """给图结果补上 llm_route 的默认字段，形状与旧端点一致。"""
    out = dict(result or {})
    out.setdefault("ok", True)
    out.setdefault("validated", True)
    out.setdefault("credential_scope", out.get("provider", "server"))
    out.setdefault("framework", framework)
    return out
