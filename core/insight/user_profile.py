#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨会话用户画像与学习进度（技术文档 5.2 落地）。

设计边界：
- 只服务**已登录用户**，文件按身份 sub 的 sha256 前缀命名，不落原始用户名 / 邮箱；
- 只存摘要字段（技能基线、目标岗位、历史差距、面试掌握度、学习进度），
  **不存简历 / JD 原文、不存回答原文**——原文零落盘红线不破；
- 本机服务端文件持久化（.profiles/），不进向量库、不外发；
- 增量更新：洞察 / 面试完成 / 学习推进各自只改自己负责的字段，避免全量重算；
- 提供清除接口，用户可控；每次写入走 privacy.audit 留痕。
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any
from core.paths import PROJECT_ROOT

ROOT = PROJECT_ROOT
PROFILE_DIR = ROOT / ".profiles"
_LOCK = threading.RLock()

# 单用户画像允许的最大摘要条目数，防止无限膨胀
MAX_GAPS = 12
MAX_MASTERY = 24
MAX_HISTORY = 12
MAX_TEXT = 120


def _key(sub: str) -> str:
    """身份标识不可逆映射为文件名，不落原始 sub。"""
    return hashlib.sha256(("zhiyin-profile:" + str(sub or "")).encode("utf-8")).hexdigest()[:24]


def _path(sub: str) -> Path:
    return PROFILE_DIR / ("profile-" + _key(sub) + ".json")


def _empty() -> dict[str, Any]:
    return {
        "schema": 1,
        "target_role": "",
        "skills_baseline": [],       # 技能基线：{name, level, basis}
        "gaps_history": [],          # 历史差距：{skill, at}
        "mastery": {},               # 掌握度：skill -> {level, evidence, at}（来自面试反馈）
        "learning": {
            "plan": [],              # 当前计划摘要：{skill, priority, week, done}
            "progress": {},          # 阶段级进度：skill -> [week bool]
            "last_plan_at": 0,
        },
        "updated_at": 0,
    }


def get(sub: str) -> dict[str, Any]:
    """读取画像；任何损坏都退回空画像，不影响主链路。"""
    if not sub:
        return _empty()
    with _LOCK:
        try:
            data = json.loads(_path(sub).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema") != 1:
                return _empty()
            base = _empty()
            base.update(data)
            return base
        except (OSError, ValueError):
            return _empty()


def save(sub: str, profile: dict[str, Any]) -> bool:
    if not sub:
        return False
    with _LOCK:
        try:
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            data = dict(profile)
            data["schema"] = 1
            _path(sub).write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except OSError:
            return False


def clear(sub: str) -> bool:
    if not sub:
        return False
    with _LOCK:
        try:
            _path(sub).unlink(missing_ok=True)
            return True
        except OSError:
            return False


def _clamp_text(value: Any) -> str:
    return str(value or "").strip()[:MAX_TEXT]


def _audit(action: str, sub: str, detail: str) -> None:
    try:
        import privacy
        privacy.audit(action, record_id=_key(sub), detail=detail)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 增量更新入口：各业务节点只更新自己负责的字段
# ---------------------------------------------------------------------------
def update_from_insight(sub: str, role: str = "", skills: list | None = None,
                        gaps: list | None = None) -> dict[str, Any]:
    """洞察对齐完成：更新目标岗位、技能基线候选与历史差距。"""
    import time
    p = get(sub)
    if role:
        p["target_role"] = _clamp_text(role)
    for name in (skills or [])[:12]:
        n = _clamp_text(name)
        if not n:
            continue
        exist = next((x for x in p["skills_baseline"] if x.get("name") == n), None)
        if not exist:
            p["skills_baseline"].append({"name": n, "level": "claimed", "basis": "用户填写/解析"})
    for gap in (gaps or [])[:8]:
        g = _clamp_text(gap)
        if g:
            p["gaps_history"].append({"skill": g, "at": int(time.time())})
    p["gaps_history"] = p["gaps_history"][-MAX_GAPS:]
    p["updated_at"] = int(time.time())
    save(sub, p)
    _audit("profile_insight", sub, "岗位=%s 技能%d 差距%d" % (
        p["target_role"][:20], len(p["skills_baseline"]), len(p["gaps_history"])))
    return p


def update_from_interview(sub: str, feedback: str = "", gaps: list | None = None,
                          skill: str = "") -> dict[str, Any]:
    """面试反馈回流：把回答中暴露的薄弱项写进掌握度（不做全量重算）。"""
    import time
    p = get(sub)
    text = _clamp_text(feedback)
    if text:
        # 只记录摘要，不存回答原文：从反馈里摘出可核对的结论词
        level = "weak" if any(w in text for w in (
            "缺", "不足", "没有", "不清", "泛泛", "未提供", "未给出", "未说明",
            "无法核对", "缺少", "建议补充", "不够")) else "stable"
        name = _clamp_text(skill) or "本轮回答"
        p["mastery"][name] = {"level": level, "evidence": text, "at": int(time.time())}
        if len(p["mastery"]) > MAX_MASTERY:
            keys = sorted(p["mastery"], key=lambda k: p["mastery"][k].get("at", 0))
            for k in keys[:len(p["mastery"]) - MAX_MASTERY]:
                p["mastery"].pop(k, None)
    for gap in (gaps or [])[:6]:
        g = _clamp_text(gap)
        if g:
            p["gaps_history"].append({"skill": g, "at": int(time.time())})
    p["gaps_history"] = p["gaps_history"][-MAX_GAPS:]
    p["updated_at"] = int(time.time())
    save(sub, p)
    _audit("profile_interview", sub, "掌握度项=%d" % len(p["mastery"]))
    return p


def update_from_plan(sub: str, plan: dict[str, Any] | None,
                     weekly_hours: int = 6) -> dict[str, Any]:
    """学习计划生成：保存计划摘要（不存阶段长文），初始化阶段进度。"""
    import time
    p = get(sub)
    summary = []
    progress = {}
    for item in ((plan or {}).get("paths") or [])[:5]:
        skill = _clamp_text(item.get("skill"))
        if not skill:
            continue
        weeks = []
        for stage in (item.get("stages") or [])[:4]:
            w = stage.get("week")
            if isinstance(w, int) and 1 <= w <= 16:
                weeks.append(w)
        summary.append({
            "skill": skill,
            "priority": str(item.get("priority") or "mid")[:8],
            "depends_on": int(item.get("depends_on") or 0) if str(item.get("depends_on") or "0").isdigit() else 0,
            "weeks": weeks,
            "done": all(progress.get(skill, {}).get(str(w), False) for w in weeks) if weeks else False,
        })
        progress[skill] = dict(p["learning"]["progress"].get(skill) or {})
    p["learning"]["plan"] = summary
    p["learning"]["progress"] = progress
    p["learning"]["weekly_hours"] = int(weekly_hours) if 1 <= int(weekly_hours or 0) <= 40 else 6
    p["learning"]["last_plan_at"] = int(time.time())
    p["updated_at"] = int(time.time())
    save(sub, p)
    _audit("profile_plan", sub, "路径%d" % len(summary))
    return p


def mark_progress(sub: str, skill: str, week: int, done: bool) -> dict[str, Any]:
    """阶段级进度勾选：只改一个布尔，不触碰原文。"""
    import time
    p = get(sub)
    name = _clamp_text(skill)
    if not name or not isinstance(week, int) or not (1 <= week <= 16):
        return p
    prog = p["learning"]["progress"].setdefault(name, {})
    prog[str(week)] = bool(done)
    for item in p["learning"]["plan"]:
        if item.get("skill") == name:
            weeks = item.get("weeks") or []
            item["done"] = bool(weeks) and all(prog.get(str(w), False) for w in weeks)
    p["updated_at"] = int(time.time())
    save(sub, p)
    _audit("profile_progress", sub, "%s 第%d周=%s" % (name[:16], week, done))
    return p


def public_view(sub: str) -> dict[str, Any]:
    """给前端的画像视图：只含摘要，不含任何原文。"""
    p = get(sub)
    if not sub:
        return {"ok": True, "logged_in": False, "profile": _empty()}
    return {
        "ok": True,
        "logged_in": True,
        "profile": {
            "target_role": p["target_role"],
            "skills_baseline": p["skills_baseline"][:12],
            "gaps_history": p["gaps_history"][-MAX_GAPS:],
            "mastery": p["mastery"],
            "learning": p["learning"],
            "updated_at": p["updated_at"],
        },
        "note": "仅摘要，无简历/JD/回答原文；本机服务端持久化，可清除。",
    }


def status() -> dict[str, Any]:
    return {
        "ok": True,
        "storage": "local server files (.profiles/, hash-keyed)",
        "raw_text_stored": False,
        "logged_in_required": True,
        "clearable": True,
    }
