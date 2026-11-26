#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由域：简历润色模板（4 个管理员写接口 + 1 个用户只读接口）。"""
from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from .common import *  # noqa: F401,F403
import auth
import privacy
import resume_templates as store

router = APIRouter()


class TemplateSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)
    name: str = Field(min_length=2, max_length=60)
    description: str = Field(default="", max_length=200)
    slots: list[str] = Field(min_length=1, max_length=9)
    enabled: bool = True
    html: str = Field(min_length=40, max_length=store._HTML_MAX)


class TemplateIdRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)


class TemplateToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)
    enabled: bool


@router.get("/api/admin/resume-templates")
def admin_templates_list(request: Request):
    """管理员可读全部模板（含停用）与源码，便于编辑。"""
    ident = auth.identity(request.cookies.get(auth.COOKIE_NAME))
    if not ident or ident.get("role") != auth.ROLE_ADMIN:
        return fail(403, "ADMIN_REQUIRED", "仅管理员可查看模板源码")
    out = []
    for meta in store.list_all():
        rec = store.read(meta["id"])
        out.append({**meta, "html": (rec or {}).get("html", "")})
    return {"ok": True, "templates": out}


@router.post("/api/admin/resume-templates")
def admin_templates_save(req: TemplateSaveRequest):
    try:
        meta = store.save(req.model_dump(), req.html)
    except store.TemplateRejected as exc:
        return fail(400, "TEMPLATE_REJECTED", str(exc))
    privacy.audit("resume_template_save", record_id=meta["id"], detail="管理员模板写入")
    return {"ok": True, "meta": meta}


@router.post("/api/admin/resume-templates/delete")
def admin_templates_delete(req: TemplateIdRequest):
    try:
        deleted = store.delete(req.id)
    except store.TemplateRejected as exc:
        return fail(400, "TEMPLATE_REJECTED", str(exc))
    if not deleted:
        return fail(404, "NOT_FOUND", "模板不存在")
    privacy.audit("resume_template_delete", record_id=req.id, detail="管理员模板删除")
    return {"ok": True, "deleted": req.id}


@router.post("/api/admin/resume-templates/toggle")
def admin_templates_toggle(req: TemplateToggleRequest):
    try:
        meta = store.toggle(req.id, req.enabled)
    except store.TemplateRejected as exc:
        return fail(400, "TEMPLATE_REJECTED", str(exc))
    if not meta:
        return fail(404, "NOT_FOUND", "模板不存在")
    privacy.audit("resume_template_toggle", record_id=req.id,
                  detail="管理员模板启用" if req.enabled else "管理员模板停用")
    return {"ok": True, "meta": meta}


@router.get("/api/resume-templates")
def public_templates_list():
    """用户侧只读：只返回已启用模板，html 在浏览器本地填充，不经服务端渲染。"""
    return {"ok": True, "templates": store.list_enabled()}
