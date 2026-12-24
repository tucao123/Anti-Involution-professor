#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历内容编排层：agent 只决定「内容怎么组织」，代码生成 DOCX，四层闸门防编造。

这是《简历润色 Agent 编排落地方案.md》的轻量落地：
- 不新建 LangGraph 图、不让视觉模型生成 Word、不让 agent 控制样式；
- agent 输出带 source_ref / used_cards 的 layout_plan_v1，本模块负责校验与回退；
- layout_plan_to_fields() 把合法计划转成 docx_template.render() 能直接吃的字段。

三条线严格分离：agent 决定内容组织，闸门决定能不能用，代码决定字体 / 分页 / DOCX。
纯函数，无 I/O、无落盘、无外发；失败一律回退，绝不牺牲现有稳定导出链路。
"""
from __future__ import annotations

import re
from typing import Any

VERSION = "layout_plan_v1"

# 6.2 section 白名单 / 6.3 mode 白名单
SECTION_KEYS = frozenset({"summary", "education", "certificates",
                          "projects", "experiences", "skills"})
MODES = frozenset({"paragraph", "lines", "bullets"})
MAX_SECTIONS = 6
MAX_ITEMS = 16
MAX_TEXT = 800

# 6.4 source_ref 白名单：解析字段 / 润色输入字段，可选 [i] 索引
_REF_RE = re.compile(r"^(summary|education_detail|certificates|honors|skills|"
                     r"target_role|projects|experiences)(?:\[(\d{1,2})\])?$")
_LIST_BASES = frozenset({"certificates", "honors", "projects", "experiences"})

# 7.2 事实令牌：数字 / 日期 / 百分比 / 英文专名 / 引号专名（与 routers/resume.py 同口径）
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|％|倍|年|月|日|元|万|w|k|K)?")
_EN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.]*")
_QUOTED_RE = re.compile(r"[“「『《]([^”」』》]{1,40})[”」』》]")
# 只排除纯连接词；技术名词（Python / SQL / AWS…）按方案 7.2 算事实，必须保留。
# 注意：这里与 local_vlm.FACT_COMMON 口径不同——那是润色器防误判，这里是拆段必须保事实。
_COMMON_EN = frozenset({"the", "and", "for", "with", "from", "that", "this"})

# 7.3 强度闸门：弱表述 → 禁止出现的强表述
_STRENGTH = (
    (("了解", "接触"), ("精通", "掌握")),
    (("参与", "协助"), ("主导", "独立负责")),
    (("学习", "练习"), ("落地", "交付")),
    (("帮助整理",), ("负责搭建",)),
)


def _fact_tokens(text: str, *, proper_only: bool = False) -> set[str]:
    """source 收全部英文词防大小写误判；输出只抓大写专名，普通改写词不算新事实。"""
    s = str(text or "")
    out: set[str] = set()
    for m in _NUM_RE.finditer(s):
        out.add("NUM:" + re.sub(r"\s+", "", m.group(0)).lower())
    for m in _QUOTED_RE.finditer(s):
        if m.group(1).strip():
            out.add("QUOTE:" + m.group(1).strip())
    for m in _EN_RE.finditer(s):
        token = m.group(0)
        if proper_only and not (token[0].isupper() and token.lower() not in _COMMON_EN):
            continue
        out.add("EN:" + token.lower())
    return out


def _resolve_ref(ref: str, source_fields: dict[str, Any]) -> str | None:
    """按白名单解析 source_ref；education_detail/honors 兼容导出字段名。"""
    match = _REF_RE.fullmatch(str(ref or "").strip())
    if not match:
        return None
    base, index_raw = match.group(1), match.group(2)
    if base in _LIST_BASES:
        values = source_fields.get(base)
        if base == "honors" and values is None:
            values = source_fields.get("certificates")
        if not isinstance(values, (list, tuple)):
            return None
        index = int(index_raw) if index_raw is not None else -1
        if index < 0 or index >= len(values):
            return None
        return str(values[index] or "")
    if index_raw is not None:
        return None
    if base == "education_detail":
        value = source_fields.get("education_detail")
        if value is None:
            value = source_fields.get("education")
        return str(value or "")
    if base == "target_role":
        value = source_fields.get("target_role")
        if value is None:
            value = source_fields.get("role")
        return str(value or "")
    value = source_fields.get(base)
    return str(value or "")


def _strength_upgrade(source: str, output: str) -> bool:
    """原文有弱表述、输出凭空升级成强表述即拦截。"""
    for weak, strong in _STRENGTH:
        if any(w in source for w in weak) and any(s in output and s not in source for s in strong):
            return True
    return False


def _note_leak(text: str, cards: dict[str, dict[str, Any]]) -> bool:
    """话术隔离：卡片 note 不得被当成事实写进正文。"""
    return any(str(card.get("note") or "").strip() in text
               for card in cards.values() if str(card.get("note") or "").strip())


def _validate_item(item: Any, section_key: str, source_fields: dict[str, Any],
                   cards: dict[str, dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """单 item 四层闸门；返回 (清洗后的 item 或 None, 错误码或空串)。"""
    if not isinstance(item, dict):
        return None, "BAD_ITEM"
    text = str(item.get("text") or "").strip()[:MAX_TEXT + 1]
    ref = str(item.get("source_ref") or "").strip()
    cards_raw = item.get("used_cards") or []
    if not text or len(text) > MAX_TEXT or not ref or not _REF_RE.fullmatch(ref):
        return None, "STRUCTURE"
    if not isinstance(cards_raw, (list, tuple)) or len(cards_raw) > 8:
        return None, "STRUCTURE"
    used = [str(cid).strip() for cid in cards_raw if str(cid).strip()]
    # 7.4 话术隔离：used_cards 必须是真实存在且启用的卡片 ID
    if any(cid not in cards for cid in used):
        return None, "CARD_UNKNOWN"
    source = _resolve_ref(ref, source_fields)
    if source is None:
        return None, "REF_UNRESOLVED"
    # 7.2 事实闸门（item 级只查「不新增」；覆盖在 section 级查，因为拆行后
    # 单条只承载部分事实）。双方都用「硬事实」：数字 / 日期 / 大写专名 / 引号专名。
    src_facts = _fact_tokens(source, proper_only=True)
    out_facts = _fact_tokens(text, proper_only=True)
    if out_facts - src_facts:
        return None, "FACT_DRIFT"
    # 7.3 强度闸门
    if _strength_upgrade(source, text):
        return None, "STRENGTH"
    # 7.4 note 不得泄漏
    if _note_leak(text, cards):
        return None, "NOTE_LEAK"
    return {"text": text, "source_ref": ref, "used_cards": used}, ""


def validate_plan(raw: Any, source_fields: dict[str, Any],
                  enabled_cards: list[dict[str, Any]]) -> tuple[list[dict[str, Any]] | None, str, dict[str, Any]]:
    """四层闸门 + 分级回退。

    返回 (sections 或 None, layout_status, report)。
    - item 失败：用 source_ref 对应原文回填该 item，used_cards 清空；
    - section 失败（key/mode/mode 非法或全部 item 失败）：丢掉该 section，导出走确定性拆段；
    - 整体失败（无合法 section）：返回 None，调用方整体回退现有 polish 结果。
    report 只记错误码计数，不记原文或差集内容（审计安全）。
    """
    report: dict[str, Any] = {"items_fallback": 0, "sections_dropped": 0, "codes": {}}
    if not isinstance(raw, dict) or str(raw.get("version") or "") != VERSION:
        return None, "fallback", report
    raw_sections = raw.get("sections")
    if not isinstance(raw_sections, list) or not raw_sections:
        return None, "fallback", report
    cards = {str(c.get("id") or ""): c for c in (enabled_cards or []) if isinstance(c, dict)}
    sections: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for raw_section in raw_sections[:MAX_SECTIONS]:
        if not isinstance(raw_section, dict):
            report["sections_dropped"] += 1
            continue
        key = str(raw_section.get("key") or "").strip()
        mode = str(raw_section.get("mode") or "").strip()
        raw_items = raw_section.get("items")
        if (key not in SECTION_KEYS or key in seen_keys or mode not in MODES
                or not isinstance(raw_items, list) or not raw_items
                or len(raw_items) > MAX_ITEMS):
            report["sections_dropped"] += 1
            continue
        cleaned: list[dict[str, Any]] = []
        for raw_item in raw_items:
            item, code = _validate_item(raw_item, key, source_fields, cards)
            if item is None:
                # item 级回退：取 source_ref 原文，保住事实；解析不到则跳过该条。
                ref = str((raw_item or {}).get("source_ref") or "")
                source = _resolve_ref(ref, source_fields)
                if source is not None and source.strip():
                    cleaned.append({"text": source.strip()[:MAX_TEXT],
                                    "source_ref": ref, "used_cards": []})
                report["items_fallback"] += 1
                report["codes"][code or "BAD_ITEM"] = report["codes"].get(code or "BAD_ITEM", 0) + 1
            else:
                cleaned.append(item)
        if not cleaned:
            report["sections_dropped"] += 1
            continue
        # section 级事实覆盖：同一 source_ref 的原文硬事实必须全部出现在该组输出里。
        # 这是「允许拆行但不允许丢事实」的关键：拆成多行时每行只带部分事实，
        # 只有把整组拼起来看才能判断原文事实是否齐全。
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in cleaned:
            grouped.setdefault(item["source_ref"], []).append(item)
        covered = True
        for ref, group in grouped.items():
            source = _resolve_ref(ref, source_fields)
            if source is None:
                continue  # item 级已判过，防御性跳过
            src_facts = _fact_tokens(source, proper_only=True)
            group_facts: set[str] = set()
            for item in group:
                group_facts |= _fact_tokens(item["text"], proper_only=True)
            if src_facts - group_facts:
                covered = False
                break
        if not covered:
            # 整节回退当前确定性拆段：丢掉该 section，导出边界会补上。
            report["sections_dropped"] += 1
            report["codes"]["FACT_COVERAGE"] = report["codes"].get("FACT_COVERAGE", 0) + 1
            continue
        seen_keys.add(key)
        sections.append({"key": key, "mode": mode, "items": cleaned})
    if not sections:
        return None, "fallback", report
    status = "ok" if not report["items_fallback"] and not report["sections_dropped"] else "fallback"
    return sections, status, report


def layout_plan_to_fields(sections: list[dict[str, Any]],
                          base_fields: dict[str, Any]) -> dict[str, Any]:
    """把合法计划转成 docx_template.render() 的字段（6 个字段一律给列表，复用列表展开）。

    只覆盖计划里出现的 section；未出现的沿用 base_fields，交给导出边界的确定性拆段。
    """
    fields: dict[str, Any] = dict(base_fields or {})
    for section in sections or []:
        key = section.get("key")
        if key not in SECTION_KEYS:
            continue
        items = [str(i.get("text") or "").strip() for i in section.get("items") or []
                 if str(i.get("text") or "").strip()]
        if not items:
            continue
        if section.get("mode") == "paragraph":
            fields[key] = [" ".join(items)]
        else:
            fields[key] = items[:MAX_ITEMS]
    return fields


def empty_plan() -> dict[str, Any]:
    """无计划时的空契约，供响应字段保持一致。"""
    return {"version": VERSION, "sections": []}
