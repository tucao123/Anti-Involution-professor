#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历润色模板（管理员提供）：仅 DOCX，本地 DOCX 原件 + meta 存储。

模板不是用户数据：只存管理员上传的 DOCX + meta，与 .privacy/、.profiles/ 物理隔离。
用户简历原文、PII、生成文件一律不进这里。模板只接受 DOCX，其他格式一律拒绝。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent / ".templates" / "resume"
# 项目自带的干净模板源（入库、随镜像分发）：运行时目录为空时用它初始化默认模板，
# 避免新部署 / 服务器容器里默认模板恒为空。管理员一旦上传过任何模板就不再注入。
SEED_DOCX = Path(__file__).resolve().parent / "data" / "default_template" / "default.docx"
SEED_META: dict[str, Any] = {
    "id": "default", "name": "标准 A4 · 单页",
    "description": "代码生成的干净 A4 骨架，空章节自动隐藏",
    "category": "默认", "rank": 0, "score": 0, "enabled": True,
}

SLOTS = ("name", "target_role", "contact", "email", "school", "age", "politics",
         "summary", "education", "experiences", "skills", "projects", "certificates")

_ID = re.compile(r"^[a-z0-9_-]{2,48}$")
_DOCX_MAX = 5 * 1024 * 1024
_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


class TemplateRejected(ValueError):
    """模板不合白名单，拒绝写入。"""


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _path(template_id: str) -> Path:
    value = str(template_id or "").strip()
    if not _ID.fullmatch(value):
        raise TemplateRejected("模板 id 只允许 2–48 位小写字母、数字、下划线或连字符")
    return ROOT / (value + ".json")


def _docx_path(template_id: str) -> Path:
    return _path(template_id).with_suffix(".docx")


def _meta_base(meta: dict[str, Any]) -> dict[str, Any]:
    m = dict(meta or {})
    if not _ID.fullmatch(str(m.get("id") or "")):
        raise TemplateRejected("模板 id 不合法")
    name = str(m.get("name") or "").strip()
    if not 2 <= len(name) <= 60:
        raise TemplateRejected("模板名称需 2–60 字")
    try:
        rank = int(m.get("rank") or 0)
        score = int(m.get("score") or 0)
    except (TypeError, ValueError):
        raise TemplateRejected("排名 / 推荐度必须是整数") from None
    if not 0 <= rank <= 999 or not -99 <= score <= 999:
        raise TemplateRejected("排名 / 推荐度超出允许范围")
    return {"id": m["id"], "name": name,
            "description": str(m.get("description") or "")[:200],
            "category": str(m.get("category") or "自定义").strip()[:24] or "自定义",
            "rank": rank, "score": score,
            "enabled": bool(m.get("enabled", True))}


# 模板标题自带的英文副标题属于版式骨架，不是用户样例事实。
TITLE_ENGLISH = ("PERSONAL RESUME", "Personal information", "Educational background",
                 "Project experience", "Campus experience", "Certificate", "Self-evaluation")


def residual_facts(raw: bytes) -> list[str]:
    """默认模板不得残留样例事实：剔除 {{slot}} 与标题英文后不得含手机 / 邮箱 / 长数字 / 英文专名。"""
    import io
    import docx_template
    try:
        from docx import Document
        doc = Document(io.BytesIO(raw))
    except Exception:
        return ["DOCX 无法解析"]
    fact = re.compile(r"1[3-9]\d{9}|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\d{4,}|[A-Za-z]{2,}")
    bad: list[str] = []
    for paragraph in docx_template._paragraphs(doc):
        visible = re.sub(r"\{\{\s*[A-Za-z_]+\s*\}\}", "", paragraph.text).strip()
        for label in TITLE_ENGLISH:
            visible = visible.replace(label, "")
        if visible and fact.search(visible):
            bad.append(visible[:60])
    return bad


def validate_docx(meta: dict[str, Any], raw: bytes) -> tuple[dict[str, Any], bytes]:
    """管理员上传的 DOCX：校验文件头 / 大小 / 占位符 / 事实残留，自动推导 slots。"""
    import docx_template
    clean = _meta_base(meta)
    if not isinstance(raw, (bytes, bytearray)) or bytes(raw[:4]) not in _ZIP_MAGIC:
        raise TemplateRejected("仅接受 DOCX 文件（文件头不符）")
    if len(raw) > _DOCX_MAX:
        raise TemplateRejected("DOCX 模板不能超过 5 MiB")
    source = bytes(raw)
    if not docx_template.available():
        raise TemplateRejected("服务端 DOCX 组件未安装，无法接收模板")
    try:
        slots = docx_template.scan(source)
    except docx_template.DocxUnavailable:
        raise TemplateRejected("DOCX 文件无法解析") from None
    if not slots:
        raise TemplateRejected("模板至少需要一个 {{slot}} 占位符")
    unknown = [s for s in slots if s not in SLOTS]
    if unknown:
        raise TemplateRejected("模板使用了未知占位符：" + ", ".join(unknown[:5]))
    if docx_template.has_external_refs(source):
        raise TemplateRejected("模板禁止外链资源")
    leftover = residual_facts(source)
    if leftover:
        raise TemplateRejected("模板残留样例事实：" + " / ".join(leftover[:3]))
    clean["format"] = "docx"
    clean["slots"] = slots
    return clean, source


def save_docx(meta: dict[str, Any], raw: bytes) -> dict[str, Any]:
    clean, source = validate_docx(meta, raw)
    ROOT.mkdir(parents=True, exist_ok=True)
    old = read(clean["id"])
    now = _now()
    clean["created_at"] = (old or {}).get("meta", {}).get("created_at") or now
    clean["updated_at"] = now
    _path(clean["id"]).write_text(json.dumps({"meta": clean}, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    _docx_path(clean["id"]).write_bytes(source)
    return clean


def read_docx(template_id: str) -> bytes | None:
    try:
        data = _docx_path(template_id).read_bytes()
        return data if data[:4] in _ZIP_MAGIC else None
    except (OSError, TemplateRejected):
        return None


def status() -> dict[str, Any]:
    import docx_template
    return {"enabled": docx_template.available(), "count": len(list_all()), "dir": str(ROOT)}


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
    original = _docx_path(template_id)
    if original.is_file():
        original.unlink()
    return True


def toggle(template_id: str, enabled: bool) -> dict[str, Any] | None:
    rec = read(template_id)
    if not rec:
        return None
    rec["meta"]["enabled"] = bool(enabled)
    rec["meta"]["updated_at"] = _now()
    _path(template_id).write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec["meta"]


def _ensure_seed() -> None:
    """首次使用时用自带干净模板初始化默认模板，只注入一次。

    标记文件保证管理员删除模板后不会被补回；也不覆盖管理员已上传的模板。
    """
    marker = ROOT / ".seeded"
    try:
        if marker.exists() or any(ROOT.glob("*.json")) or not SEED_DOCX.is_file():
            return
        save_docx(SEED_META, SEED_DOCX.read_bytes())
        ROOT.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
    except (OSError, TemplateRejected):
        # 种子损坏或 DOCX 组件未就绪时静默跳过，不阻塞列表读取；管理员仍可上传。
        pass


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
    # 用户侧导出固定取 templates[0]，顺序必须由优先级决定而非注入时间：
    # 种子模板每次重建都会写入新的 updated_at，按时间排会把简化骨架顶到第一位，
    # 覆盖用户原本的精美排版。rank/score 高者优先（blue_photo_free 为 999/999）。
    def _priority(m: dict[str, Any]) -> tuple[int, int, str]:
        try:
            rank = int(m.get("rank") or 0)
        except (TypeError, ValueError):
            rank = 0
        try:
            score = int(m.get("score") or 0)
        except (TypeError, ValueError):
            score = 0
        return (rank, score, str(m.get("updated_at") or ""))

    return sorted(out, key=_priority, reverse=True)


def list_enabled() -> list[dict[str, Any]]:
    """用户侧只读：只返回启用模板元信息；DOCX 原件不下发，浏览器不接触模板内容。"""
    out = []
    for meta in list_all():
        if meta.get("enabled"):
            out.append({"meta": meta})
    return out
