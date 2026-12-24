#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""表达范式卡片库：无实体、无数字的句式骨架，仅用于润色 prompt 的句式示范。

与 rag_store 严格分离：卡片体量小、按 tags 匹配、以整卡为单位，不切片、不向量化。
管理员维护自定义卡；内置卡只能停用不能编辑，避免把事实写进源头。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from core.paths import PROJECT_ROOT

ROOT = PROJECT_ROOT / ".templates" / "phrases"

TYPES = ("quant_result", "project_challenge", "skill_application", "responsibility")
TYPE_LABELS = {
    "quant_result": "可核对成果",
    "project_challenge": "项目难点与解法",
    "skill_application": "技术栈落地",
    "responsibility": "职责动作",
}

_ID = re.compile(r"^[a-z0-9_-]{2,48}$")
# 事实串味源头闸门：数字 / 年份 / 百分比 / 倍数 / 英文专名 / 引号实体 / 机构产品词。
_BAD_FACT = re.compile(
    r"\d|"
    r"[零〇一二三四五六七八九十百千万两]+\s*(?:年|月|日|次|项|个|倍|%|％|元|万)|"
    r"(?:19|20)\d{2}|%|％|倍|"
    r"[A-Za-z]{2,}|"
    r"[\"'`“”「」『』《》]|"
    r"公司|学校|大学|学院|机构|品牌|产品名|项目名|证书名",
    re.I,
)
_SLOT = re.compile(r"〔[^〕]{1,12}〕")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
_ASCII = re.compile(r"[A-Za-z][A-Za-z0-9+#.]*")

# 中文事实不能只按数字 / 英文 / 机构名拦：业务名词同样会串味。
# 骨架里允许留下的中文只有通用动词与连接词，其余一律抽成槽位或直接拒绝。
_SAFE_WORDS = (
    "可核对", "独立", "承担", "协同", "支持", "推进", "协作", "沉淀", "服务",
    "负责", "梳理", "引入", "改进", "改善至", "围绕", "拆解", "形成", "采用", "解决",
    "通过", "实现", "搭建", "使用", "基于", "覆盖", "交付", "支撑", "改善",
    "面对", "最终", "优化", "提升", "完成", "推动", "将", "让", "使", "在",
    "下", "以", "并", "与", "及", "为", "从", "到", "对", "的",
)
_SAFE_TAGS = frozenset({
    "成果", "提升", "效率", "指标", "结果", "核对", "优化", "产出", "难点",
    "约束", "解法", "限制", "协作", "方案", "交付", "技术栈", "实现", "功能",
    "环节", "搭建", "落地", "覆盖", "支撑", "独立", "承担", "范围", "协同",
    "推进", "沉淀", "服务", "问题", "流程", "动作", "目标", "职责", "经验",
})
_SAFE_SLOTS = frozenset({
    "专名", "某单位", "模块", "动作", "方法", "指标", "结果", "目标", "流程",
    "约束", "问题", "限制", "任务", "方案", "思路", "技术栈", "功能", "具体环节", "范围",
    "事项", "产出", "角色", "环节", "对象", "内容", "数据", "专案", "条件",
})


def _skeleton_cn_ok(text: str) -> bool:
    """非槽位中文只能是通用句式词；业务名词视为事实残留。"""
    for run in _CJK.findall(text):
        pos = 0
        while pos < len(run):
            word = next((w for w in _SAFE_WORDS if run.startswith(w, pos)), None)
            if word is None:
                return False
            pos += len(word)
    return True


# 内置卡：全部是句式骨架，不含任何真实事实；pattern 通过同一套入库闸门才能进入。
BUILTIN_CARDS: tuple[dict[str, Any], ...] = (
    {"id": "builtin_quant_01", "type": "quant_result",
     "tags": ["成果", "提升", "效率", "指标"],
     "pattern": "负责〔模块〕的〔动作〕，通过〔方法〕，使〔指标〕改善至〔结果〕",
     "note": "有明确前后对比时使用；无基线数据不要补数字。"},
    {"id": "builtin_quant_02", "type": "quant_result",
     "tags": ["结果", "核对", "优化", "产出"],
     "pattern": "围绕〔目标〕梳理〔流程〕，引入〔方法〕，让〔指标〕形成可核对的〔结果〕",
     "note": "强调动作与结果的对应关系，不替用户补口径。"},
    {"id": "builtin_challenge_01", "type": "project_challenge",
     "tags": ["难点", "约束", "解法", "结果"],
     "pattern": "面对〔约束〕，采用〔思路〕解决〔问题〕，最终〔结果〕",
     "note": "适合写项目里的取舍；约束必须来自用户原文。"},
    {"id": "builtin_challenge_02", "type": "project_challenge",
     "tags": ["限制", "协作", "方案", "交付"],
     "pattern": "在〔限制〕下拆解〔任务〕，以〔方案〕推进协作，交付〔结果〕",
     "note": "只在用户写过协作与限制时使用。"},
    {"id": "builtin_skill_01", "type": "skill_application",
     "tags": ["技术栈", "实现", "功能", "环节"],
     "pattern": "使用〔技术栈〕实现〔功能〕，负责〔具体环节〕",
     "note": "技术栈只能填用户已有的词。"},
    {"id": "builtin_skill_02", "type": "skill_application",
     "tags": ["搭建", "落地", "覆盖", "支撑"],
     "pattern": "基于〔技术栈〕搭建〔功能〕，覆盖〔环节〕并支撑〔结果〕",
     "note": "不要因为示范句式而新增技术名。"},
    {"id": "builtin_resp_01", "type": "responsibility",
     "tags": ["独立", "承担", "交付", "范围"],
     "pattern": "独立承担〔事项〕，交付〔产出〕，覆盖〔范围〕",
     "note": "只有原文明确独立负责时才用，不能升级强度。"},
    {"id": "builtin_resp_02", "type": "responsibility",
     "tags": ["协同", "推进", "沉淀", "服务"],
     "pattern": "协同〔角色〕推进〔事项〕，沉淀〔产出〕，服务〔范围〕",
     "note": "适合跨角色协作，但不得把协助写成主导。"},
)

MAX_PER_TYPE = 40
MAX_TAGS = 8
MAX_PATTERN = 160


class CardRejected(ValueError):
    """卡片不合规：拒绝写入，不进润色 prompt。"""


def _file() -> Path:
    return ROOT / "cards.json"


def _default_store() -> dict[str, Any]:
    return {"overrides": {}, "custom": []}


def _load() -> dict[str, Any]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _default_store()
    if not isinstance(data, dict):
        return _default_store()
    overrides = data.get("overrides")
    custom = data.get("custom")
    return {
        "overrides": overrides if isinstance(overrides, dict) else {},
        "custom": custom if isinstance(custom, list) else [],
    }


def _save(data: dict[str, Any]) -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _clean_card(raw: dict[str, Any], *, builtin: bool = False) -> dict[str, Any]:
    """入库闸门：pattern 不得含任何可抄的事实。内置卡在加载时也过同一闸门。"""
    m = dict(raw or {})
    card_id = str(m.get("id") or "").strip()
    if not _ID.fullmatch(card_id):
        raise CardRejected("卡片 id 只允许 2–48 位小写字母、数字、下划线或连字符")
    card_type = str(m.get("type") or "").strip()
    if card_type not in TYPES:
        raise CardRejected("卡片类型必须是四类之一：" + ", ".join(TYPES))
    tags_raw = m.get("tags") or []
    if not isinstance(tags_raw, list) or not 1 <= len(tags_raw) <= MAX_TAGS:
        raise CardRejected("tags 需为 1–%d 个关键词" % MAX_TAGS)
    tags: list[str] = []
    for tag in tags_raw:
        value = str(tag or "").strip()
        if not 1 <= len(value) <= 12:
            raise CardRejected("每个 tag 需 1–12 字")
        if _BAD_FACT.search(value) or value not in _SAFE_TAGS:
            raise CardRejected("tags 只能用通用关键词，不得含数字、英文专名或业务实体词")
        if value not in tags:
            tags.append(value)
    pattern = str(m.get("pattern") or "").strip()
    if not 4 <= len(pattern) <= MAX_PATTERN:
        raise CardRejected("pattern 长度需在 4–%d 字之间" % MAX_PATTERN)
    if _BAD_FACT.search(pattern):
        raise CardRejected("pattern 禁止数字、年份、英文专名、引号实体与机构产品名")
    slots = _SLOT.findall(pattern)
    if not slots or len(slots) > 8:
        raise CardRejected("pattern 需含 1–8 个〔槽位〕")
    if pattern.count("〔") != pattern.count("〕"):
        raise CardRejected("pattern 中的槽位括号未闭合")
    if any(name[1:-1] not in _SAFE_SLOTS for name in slots):
        raise CardRejected("槽位名必须是通用类别，不得把业务词写进〔槽位〕")
    if not _skeleton_cn_ok(_SLOT.sub("", pattern)):
        raise CardRejected("pattern 残留中文业务事实，必须抽成〔槽位〕")
    return {
        "id": card_id,
        "type": card_type,
        "tags": tags,
        "pattern": pattern,
        "note": str(m.get("note") or "")[:200],
        "enabled": bool(m.get("enabled", True)),
        "builtin": bool(builtin),
    }


def cards() -> list[dict[str, Any]]:
    """返回全部卡片：内置卡（带启停覆盖）+ 自定义卡。"""
    store = _load()
    overrides = store["overrides"]
    out: list[dict[str, Any]] = []
    for raw in BUILTIN_CARDS:
        item = dict(raw)
        override = overrides.get(item["id"])
        if isinstance(override, dict) and "enabled" in override:
            item["enabled"] = bool(override["enabled"])
        try:
            out.append(_clean_card(item, builtin=True))
        except CardRejected:
            # 内置卡若被改坏，绝不进入 prompt；保持源头无事实。
            continue
    for raw in store["custom"]:
        if not isinstance(raw, dict):
            continue
        try:
            out.append(_clean_card(raw))
        except CardRejected:
            continue
    order = {t: i for i, t in enumerate(TYPES)}
    return sorted(out, key=lambda c: (order.get(c["type"], 99), c["id"]))


def enabled_cards() -> list[dict[str, Any]]:
    return [c for c in cards() if c["enabled"]]


def save_card(payload: dict[str, Any]) -> dict[str, Any]:
    clean = _clean_card(payload)
    if any(c["id"] == clean["id"] and c["builtin"] for c in cards()):
        raise CardRejected("内置卡不可编辑，只能停用")
    store = _load()
    custom = [c for c in store["custom"] if isinstance(c, dict)]
    idx = next((i for i, c in enumerate(custom) if str(c.get("id")) == clean["id"]), -1)
    if idx >= 0:
        custom[idx] = clean
    else:
        same_type = sum(1 for c in custom if str(c.get("type")) == clean["type"]
                        and str(c.get("id")) != clean["id"])
        if same_type >= MAX_PER_TYPE:
            raise CardRejected("每类自定义卡最多 %d 条" % MAX_PER_TYPE)
        custom.append(clean)
    store["custom"] = custom
    _save(store)
    return clean


def toggle(card_id: str, enabled: bool) -> dict[str, Any] | None:
    target = next((c for c in cards() if c["id"] == card_id), None)
    if not target:
        return None
    store = _load()
    if target["builtin"]:
        overrides = store["overrides"]
        overrides[card_id] = {"enabled": bool(enabled)}
        store["overrides"] = overrides
    else:
        custom = [c for c in store["custom"] if isinstance(c, dict)]
        for item in custom:
            if str(item.get("id")) == card_id:
                item["enabled"] = bool(enabled)
                item["updated_at"] = ""
        store["custom"] = custom
    _save(store)
    return {**target, "enabled": bool(enabled)}


def delete(card_id: str) -> bool:
    target = next((c for c in cards() if c["id"] == card_id), None)
    if not target or target["builtin"]:
        return False
    store = _load()
    before = len(store["custom"])
    store["custom"] = [c for c in store["custom"]
                       if not (isinstance(c, dict) and str(c.get("id")) == card_id)]
    if len(store["custom"]) == before:
        return False
    _save(store)
    return True


def _tokens(text: str) -> set[str]:
    s = str(text or "").lower()
    out = set(_ASCII.findall(s))
    for run in _CJK.findall(s):
        out.add(run)
        for i in range(len(run) - 1):
            out.add(run[i:i + 2])
    return out


def match(texts: list[str] | tuple[str, ...], limit: int = 4) -> list[dict[str, Any]]:
    """按经历文本关键词匹配卡片：每类 top 2，总数 ≤4；无命中返回空。"""
    blob = " ".join(str(x or "") for x in (texts or []))[:6000]
    if not blob.strip():
        return []
    tokens = _tokens(blob)
    scored: list[tuple[int, dict[str, Any]]] = []
    for card in enabled_cards():
        score = 0
        for tag in card["tags"]:
            if tag.lower() in blob.lower():
                score += 3
            else:
                score += min(2, len(_tokens(tag) & tokens))
        if score > 0:
            scored.append((score, card))
    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    by_type: dict[str, list[dict[str, Any]]] = {}
    for _, card in scored:
        by_type.setdefault(card["type"], []).append(card)
    out: list[dict[str, Any]] = []
    for card_type in TYPES:
        out.extend(by_type.get(card_type, [])[:2])
    return out[:max(0, min(4, limit))]


# ---- 从模板 / 优秀简历提取话术骨架（方案 4.8）----
# 只抽象句式：事实全部换成槽位，过同一套入库闸门；不切片、不向量化、不新建 agent。
_QUOTED = re.compile(r"[\"'`“”「」『』《》][^\"'`“”「」『』《》]{1,20}[\"'`“”「」『』《》]")
_ORG = re.compile(r"[\u4e00-\u9fff]{2,10}(?:大学(?!生)|学院|公司|集团|科技|平台|系统)|阿里|腾讯|字节|华为|百度|京东|美团|滴滴")
_NUM = re.compile(r"\d+(?:\.\d+)?\s*%?|[零〇一二三四五六七八九十百千万两]+\s*(?:年|月|日|次|项|个|倍|%|％|元|万|类)")
_EN = re.compile(r"[A-Za-z][A-Za-z0-9+#./\-]*")
_SENT_SPLIT = re.compile(r"[。；;\n]+")
_LABEL_PREFIX = re.compile(r"^(?:项目简介|技术栈|核心职责|专业技能|教育背景|工作经历|项目经历|荣誉奖项|个人简介)[：:]\s*")
_TYPE_HINTS = (
    ("quant_result", ("提升", "降低", "减少", "提高", "效率", "响应", "吞吐", "成功率", "改善", "指标")),
    ("project_challenge", ("面对", "解决", "确保", "问题", "难点", "约束", "一致", "异常", "避免")),
    ("skill_application", ("使用", "基于", "采用", "集成", "实现", "开发", "搭建", "结合")),
)
_DEFAULT_TAGS = {
    "quant_result": ["结果", "效率", "指标"],
    "project_challenge": ["难点", "约束", "解法"],
    "skill_application": ["技术栈", "实现", "落地"],
    "responsibility": ["承担", "交付", "范围"],
}


def _abstract_cn(segment: str) -> str:
    """中文业务词不留原文：只保留通用句式词，其余整段换成〔事项〕。"""
    out: list[str] = []
    pos = 0
    while pos < len(segment):
        if not _CJK_CHAR.match(segment[pos]):
            out.append(segment[pos])
            pos += 1
            continue
        word = next((w for w in _SAFE_WORDS if segment.startswith(w, pos)), None)
        if word:
            out.append(word)
            pos += len(word)
            continue
        end = pos
        while end < len(segment) and _CJK_CHAR.match(segment[end]):
            end += 1
        out.append("〔事项〕")
        pos = end
    return "".join(out)


def _abstract(sentence: str) -> str:
    text = _QUOTED.sub("〔专名〕", sentence)
    text = _ORG.sub("〔某单位〕", text)
    text = _NUM.sub("〔指标〕", text)
    text = _EN.sub("〔技术栈〕", text)
    return "".join(part if part.startswith("〔") and part.endswith("〕")
                   else _abstract_cn(part)
                   for part in re.split(r"(〔[^〕]{1,12}〕)", text))


def extract_from_text(text: str, limit: int = 8) -> list[dict[str, Any]]:
    """把简历段落抽象成无实体无数字的句式骨架，返回待管理员确认的候选卡。"""
    import hashlib
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in _SENT_SPLIT.split(str(text or "")):
        sentence = _LABEL_PREFIX.sub("", raw.strip(" 　·•-—"))
        if not 20 <= len(sentence) <= 160 or sentence.startswith("〔"):
            continue
        pattern = re.sub(r"\s+", "", re.sub(r"[+＋、，,。；;]$", "", _abstract(sentence)))
        if pattern in seen or pattern.startswith("〔"):
            continue
        seen.add(pattern)
        card_type = next((t for t, words in _TYPE_HINTS if any(w in pattern for w in words)),
                         "responsibility")
        payload = {
            "id": "extract_" + hashlib.md5(pattern.encode("utf-8")).hexdigest()[:8],
            "type": card_type,
            "tags": _DEFAULT_TAGS[card_type],
            "pattern": pattern,
            "note": "从模板话术抽象，事实已抹除；请确认后再入库",
        }
        try:
            out.append(_clean_card(payload))
        except CardRejected:
            continue
        if len(out) >= max(1, min(limit, 40)):
            break
    return out


def format_examples(selected: list[dict[str, Any]]) -> str:
    """拼 few-shot 示范段；note 只给管理员看，绝不送模型。"""
    if not selected:
        return ""
    lines = ["表达范式示范（仅参考句式与节奏，不是事实来源）："]
    for i, card in enumerate(selected[:3], 1):
        label = TYPE_LABELS.get(card.get("type", ""), card.get("type", "范式"))
        lines.append("%d. [%s] %s" % (i, label, card.get("pattern", "")))
    lines.append("槽位只能填用户原文已有的信息；没有的内容留空，不要补。")
    return "\n".join(lines)
