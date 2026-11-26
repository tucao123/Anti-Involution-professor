#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专家 Agent 层（LangGraph 编排）。

设计红线（与方案一致，任何节点都不得突破）：
1. 检索只查 D 级公开索引；C 级用户原文零落盘、默认不外发。
2. 每个 LLM 节点外发前必经 before_model 闸门（PII + C 级字段拦截）。
3. 结构化输出仍复用 llm.SCHEMAS（Pydantic），校验失败降级、不渲染坏数据。
4. checkpointer 只存阶段/摘要，不存 JD/简历原文；thread 删除即清空。
5. 任一层依赖缺失（langgraph / langchain / 检索 / LLM）都自动降级到 legacy 路径。

对外只暴露各图的 run_* 函数与开关查询，routers/expert.py 按 AGENT_FRAMEWORK 分发。
"""
from __future__ import annotations

from typing import Any


def framework() -> str:
    """当前框架：langgraph（默认）| legacy。缺依赖时即使配置为 langgraph 也返回 legacy。"""
    try:
        from secure_config import cfg
        mode = (cfg.get("AGENT_FRAMEWORK", "langgraph") or "langgraph").strip().lower()
    except Exception:
        mode = "langgraph"
    if mode not in ("langgraph", "legacy"):
        mode = "langgraph"
    if mode == "langgraph" and not available():
        return "legacy"
    return mode


def available() -> bool:
    """LangGraph/LangChain 1.x 是否齐全可用。"""
    try:
        from langgraph.graph import StateGraph, START, END  # noqa: F401
        from langgraph.checkpoint.memory import InMemorySaver  # noqa: F401
        from langchain_core.tools import tool  # noqa: F401
        from langchain_core.language_models import BaseChatModel  # noqa: F401
        return True
    except Exception:
        return False


def status() -> dict[str, Any]:
    """供 /api/health / 控制台展示，不含任何密钥。"""
    return {
        "framework": framework(),
        "langgraph_available": available(),
        "configured": _configured_mode(),
        "graphs": ["insight", "coach", "learning_path", "interview"],
        "fallback": "legacy llm.generate + local rule engine",
    }


def _configured_mode() -> str:
    try:
        from secure_config import cfg
        return (cfg.get("AGENT_FRAMEWORK", "langgraph") or "langgraph").strip().lower()
    except Exception:
        return "langgraph"
