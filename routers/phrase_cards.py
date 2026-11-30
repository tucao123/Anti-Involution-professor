#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由域：表达范式卡片管理（管理员写 + 管理员只读，用户侧由润色链路内部读取）。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from .common import *  # noqa: F401,F403
import auth
import phrase_cards as store
import privacy

router = APIRouter()


class PhraseCardSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)
    type: str = Field(pattern=r"^(quant_result|project_challenge|skill_application|responsibility)$")
    tags: list[str] = Field(min_length=1, max_length=store.MAX_TAGS)
    pattern: str = Field(min_length=4, max_length=store.MAX_PATTERN)
    note: str = Field(default="", max_length=200)
    enabled: bool = True


class PhraseExtractRequest(BaseModel):
    """从默认模板或粘贴的简历提取话术骨架；只返回候选，不直接入库。"""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(default="", max_length=32)
    text: str = Field(default="", max_length=12000)


class PhraseIdRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)


class PhraseToggleRequest(PhraseIdRequest):
    enabled: bool


def _admin(request: Request) -> bool:
    ident = auth.identity(request.cookies.get(auth.COOKIE_NAME))
    return bool(ident and ident.get("role") == auth.ROLE_ADMIN)


@router.get("/api/admin/phrase-cards")
def admin_phrase_cards(request: Request):
    if not _admin(request):
        return fail(403, "ADMIN_REQUIRED", "仅管理员可查看表达范式卡片")
    return {"ok": True, "cards": store.cards(), "types": store.TYPE_LABELS}


@router.post("/api/admin/phrase-cards")
def save_phrase_card(req: PhraseCardSaveRequest):
    try:
        card = store.save_card(req.model_dump())
    except store.CardRejected as exc:
        return fail(400, "CARD_REJECTED", str(exc))
    privacy.audit("phrase_card_save", record_id=card["id"], detail="范式卡片写入")
    return {"ok": True, "card": card}


@router.post("/api/admin/phrase-cards/extract")
def extract_phrase_cards(request: Request, req: PhraseExtractRequest):
    if not _admin(request):
        return fail(403, "ADMIN_REQUIRED", "仅管理员可从模板提取话术")
    text = req.text.strip()
    if req.source == "default":
        from pathlib import Path
        source = store.ROOT / "sources" / "default_source.txt"
        if source.is_file():
            text = source.read_text(encoding="utf-8")[:12000]
        else:
            import io
            import docx
            import resume_templates as templates
            raw = templates.read_docx("default")
            if not raw:
                return fail(404, "NOT_FOUND", "默认模板与话术源都不存在，无法提取")
            text = "\n".join(p.text for p in docx.Document(io.BytesIO(raw)).paragraphs
                             if p.text.strip())
    if not text:
        return fail(400, "NO_TEXT", "请先提供简历文本或指定默认模板")
    cards = store.extract_from_text(text)
    return {"ok": True, "cards": cards,
            "note": "候选仅抽象句式、无实体无数字；请逐条确认后保存才入库"}


@router.post("/api/admin/phrase-cards/toggle")
def toggle_phrase_card(req: PhraseToggleRequest):
    card = store.toggle(req.id, req.enabled)
    if not card:
        return fail(404, "NOT_FOUND", "卡片不存在")
    privacy.audit("phrase_card_toggle", record_id=req.id,
                  detail="范式卡片启用" if req.enabled else "范式卡片停用")
    return {"ok": True, "card": card}


@router.post("/api/admin/phrase-cards/delete")
def delete_phrase_card(req: PhraseIdRequest):
    if not store.delete(req.id):
        return fail(400, "CARD_REJECTED", "卡片不存在或内置卡不可删除")
    privacy.audit("phrase_card_delete", record_id=req.id, detail="范式卡片删除")
    return {"ok": True, "deleted": req.id}
