#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历润色模板（管理员提供）：本地文本存储 + 占位符 / XSS 白名单校验。

模板不是用户数据：只存管理员上传的 HTML + meta，与 .privacy/、.profiles/ 物理隔离。
用户简历原文、PII、生成文件一律不进这里。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent / ".templates" / "resume"

SLOTS = ("name", "target_role", "contact", "summary", "education",
         "experiences", "skills", "projects", "certificates")

_ID = re.compile(r"^[a-z0-9_-]{2,48}$")
_TOKEN = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}")
_BAD_HTML = re.compile(r"<\s*script|<\s*iframe|<\s*object|<\s*embed|javascript:|\bon[a-z]+\s*=", re.I)
_EXTERNAL = re.compile(r"(?:src|href)\s*=\s*[\"']?\s*(?:https?:)?//", re.I)
_HTML_MAX = 20000


class TemplateRejected(ValueError):
    """模板不合白名单，拒绝写入。"""


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _path(template_id: str) -> Path:
    value = str(template_id or "").strip()
    if not _ID.fullmatch(value):
        raise TemplateRejected("模板 id 只允许 2–48 位小写字母、数字、下划线或连字符")
    return ROOT / (value + ".json")


def validate(meta: dict[str, Any], html: str) -> tuple[dict[str, Any], str]:
    """校验元信息与模板源码；任何不合规都抛 TemplateRejected。"""
    m = dict(meta or {})
    if not _ID.fullmatch(str(m.get("id") or "")):
        raise TemplateRejected("模板 id 不合法")
    name = str(m.get("name") or "").strip()
    if not 2 <= len(name) <= 60:
        raise TemplateRejected("模板名称需 2–60 字")
    description = str(m.get("description") or "")[:200]
    slots = m.get("slots") or []
    if not isinstance(slots, list) or not slots or any(s not in SLOTS for s in slots):
        raise TemplateRejected("slots 只能是允许的字段名，且不能为空")
    source = str(html or "")
    if not 40 <= len(source) <= _HTML_MAX:
        raise TemplateRejected("模板 HTML 长度需在 40–%d 字之间" % _HTML_MAX)
    if _BAD_HTML.search(source) or _EXTERNAL.search(source) or "url(" in source.lower():
        raise TemplateRejected("模板禁止脚本、事件属性、外链资源与远程 CSS")
    used = _TOKEN.findall(source)
    if any(s not in SLOTS for s in used):
        raise TemplateRejected("模板使用了未知占位符")
    if "{{" in _TOKEN.sub("", source) or "}}" in _TOKEN.sub("", source):
        raise TemplateRejected("模板存在未闭合或非法占位符")
    clean = {
        "id": m["id"], "name": name, "description": description,
        "slots": list(dict.fromkeys(slots)), "enabled": bool(m.get("enabled", True)),
    }
    return clean, source


def save(meta: dict[str, Any], html: str) -> dict[str, Any]:
    clean, source = validate(meta, html)
    ROOT.mkdir(parents=True, exist_ok=True)
    old = read(clean["id"])
    now = _now()
    clean["created_at"] = (old or {}).get("meta", {}).get("created_at") or now
    clean["updated_at"] = now
    target = _path(clean["id"])
    target.write_text(json.dumps({"meta": clean, "html": source}, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    return clean


def read(template_id: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_path(template_id).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("meta"), dict) else None
    except (OSError, ValueError, TemplateRejected):
        return None


def delete(template_id: str) -> bool:
    target = _path(template_id)
    if not target.is_file():
        return False
    target.unlink()
    return True


def toggle(template_id: str, enabled: bool) -> dict[str, Any] | None:
    rec = read(template_id)
    if not rec:
        return None
    rec["meta"]["enabled"] = bool(enabled)
    rec["meta"]["updated_at"] = _now()
    _path(template_id).write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec["meta"]


def list_all() -> list[dict[str, Any]]:
    ROOT.mkdir(parents=True, exist_ok=True)
    out = []
    for file in ROOT.glob("*.json"):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            if isinstance(data.get("meta"), dict):
                out.append(data["meta"])
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda x: str(x.get("updated_at") or ""), reverse=True)


def list_enabled() -> list[dict[str, Any]]:
    """用户侧：只返回启用模板，带 html 供浏览器本地填充。"""
    out = []
    for meta in list_all():
        if not meta.get("enabled"):
            continue
        rec = read(meta["id"])
        if rec:
            out.append({"meta": meta, "html": str(rec.get("html") or "")})
    return out
