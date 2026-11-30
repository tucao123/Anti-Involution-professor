#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LangGraph 状态定义（TypedDict）。

红线：状态里只放阶段标识、检索摘要、校验后的结构化片段；
JD/简历原文、用户回答原文不进入 checkpointer（避免原文落盘）。
"""
from __future__ import annotations

from typing import Any, TypedDict


class BaseState(TypedDict, total=False):
    task: str
    error: str
    trace: list[str]
    validated: bool
    data: dict[str, Any]
    provider: str
    credential_scope: str
    model: str


class InsightState(BaseState, total=False):
    """洞察图：解析字段 → 检索 → 解读 → 补学动作 → 校验。"""
    payload: dict[str, Any]
    materials: list[dict[str, Any]]
    reading: str
    focus: list[str]


class CoachState(BaseState, total=False):
    """辅导图：意图 → 检索 → 判断证据是否够 → 回答 → 校验。

    只放结构化摘要与检索证据：COACH_CTX / project 都是短名与动作，不是用户原文。
    """
    message: str
    career_context: str
    intent: str
    intent_detail: dict[str, Any]
    app_context: dict[str, Any]
    project: str
    slots: list[str]
    docs: list[dict[str, str]]
    history: list[dict[str, str]]
    materials: list[dict[str, Any]]
    retrieve_round: int
    evidence_enough: bool
    answer: str
    focus: list[str]


class LearningState(BaseState, total=False):
    """定向学习图：岗位证据 → 技术栈方向 → 校验。

    只放缺口短句、岗位背景摘要与检索证据，不存用户原文进 checkpointer。
    """
    gaps: list[str]
    role: str
    career_context: str
    parsed_profile: dict[str, Any]
    skills: list[str]
    pace: str
    materials: list[dict[str, Any]]


class InterviewState(BaseState, total=False):
    """面试图状态（方案核心）：四阶段 + 缺口联动 + 双索引 + 逐题反馈 + 报告。

    gaps 从 INSIGHT.gaps 进入状态，全程可读；项目追问/压力面节点必须从中挑一项。
    qa 只保留每轮回答的摘要（前 200 字），不存完整原文进 checkpointer。
    """
    role: str
    mode: str
    stage: int                      # 0..3 对应自我介绍/项目追问/压力面/反问
    gaps: list[str]
    job_materials: list[dict[str, Any]]
    talk_materials: list[dict[str, Any]]
    materials: list[dict[str, Any]]
    question: str
    answer: str
    last_answer: str
    stage_name: str
    turns: int
    qa: list[dict[str, Any]]
    feedback: dict[str, Any]
    report: dict[str, Any]
    thread_id: str
