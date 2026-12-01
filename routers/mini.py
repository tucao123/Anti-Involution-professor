#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小程序适配层：只做协议适配，不复制业务逻辑。

- wx.login code 换 Bearer token（不写 cookie）
- multipart 上传文件 → 复用本地 VLM 统一解析入口
- DOCX 导出复用现有导出函数，返回二进制字节
- 长任务提交 / 轮询，复用现有业务纯函数，避免小程序长连接超时
"""
from __future__ import annotations

import base64
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

import auth
import coach
import hybrid
import jtbd
import resume_llm

from .common import (AuthWxMiniLoginRequest, LocalVLMExtractRequest, auth, fail)
from .resume import local_vlm_extract
from .resume_templates import ResumeExportRequest, resume_export
from . import resume_templates as _templates

router = APIRouter()

# ---- 长任务：进程内 TTL 缓存，重启即失效，与原辅导会话口径一致 ----
_TASKS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="zhiyin-mini")
_TASK_TTL = 30 * 60
_STAGES = ("已提交", "服务端处理中", "整理结果", "完成")


def _clean_tasks() -> None:
    now = time.time()
    stale = [k for k, v in _TASKS.items() if now - v["created"] > _TASK_TTL]
    for key in stale:
        _TASKS.pop(key, None)


def _execute(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    if kind == "coach_chat":
        return coach.chat(payload.get("session_id"), str(payload.get("message") or "")[:600], True)
    if kind == "jtbd_evidence":
        return jtbd.evidence(str(payload.get("jd_text") or ""), str(payload.get("resume_text") or ""))
    if kind == "hybrid_search":
        return hybrid.search(str(payload.get("q") or ""), int(payload.get("top_k") or 8))
    if kind == "resume_polish":
        return resume_llm.run("resume_polish", payload, mode="local")
    raise ValueError("UNKNOWN_TASK")


def _runner(task_id: str, kind: str, payload: dict[str, Any]) -> None:
    with _LOCK:
        if task_id in _TASKS:
            _TASKS[task_id]["status"] = "running"
            _TASKS[task_id]["stage"] = _STAGES[1]
    try:
        result = _execute(kind, payload)
        with _LOCK:
            _TASKS[task_id].update(status="done", stage=_STAGES[3], result=result)
    except Exception as exc:
        with _LOCK:
            _TASKS[task_id].update(status="failed", stage="失败",
                                   error=(str(exc) or type(exc).__name__)[:200])


# ---- 登录 ----
@router.post("/api/auth/wx/login")
def wx_login(req: AuthWxMiniLoginRequest):
    try:
        ident = auth.mini_login(req.code)
    except auth.AuthError as exc:
        return fail(exc.status, exc.code, exc.message)
    token = auth.issue(ident["role"], ident["sub"], ident["name"], demo=ident["demo"])
    body: dict[str, Any] = {
        "ok": True, "logged_in": True, "token": token,
        "role": ident["role"], "demo": ident["demo"],
    }
    if ident["demo"]:
        body["notice"] = "小程序演示登录，不代表真实微信用户"
    return body


@router.post("/api/auth/wx/logout")
def wx_logout(request: Request):
    auth.revoke(auth.token_from(request))
    return {"ok": True, "logged_in": False}


# ---- 简历文件解析：multipart → 复用现有统一解析入口 ----
@router.post("/api/mini/resume/extract")
async def mini_resume_extract(request: Request, file: UploadFile = File(...)):
    data = await file.read()
    try:
        if not data or len(data) > 10 * 1024 * 1024:
            return fail(413, "FILE_SIZE_INVALID", "文件需在 1 B – 10 MiB 之间")
        name = (file.filename or "").strip()
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in ("jpg", "jpeg", "png", "webp", "bmp"):
            mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                    "webp": "image/webp", "bmp": "image/bmp"}[ext]
            req = LocalVLMExtractRequest(
                mode="image", model_mode="local",
                image_base64=base64.b64encode(data).decode("ascii"), image_mime=mime)
        elif ext in ("pdf", "docx"):
            req = LocalVLMExtractRequest(
                mode="file", model_mode="local",
                file_base64=base64.b64encode(data).decode("ascii"), file_name=name)
        else:
            return fail(400, "FILE_TYPE_NOT_ALLOWED", "仅支持 jpg/png/webp/bmp/pdf/docx")
        return await run_in_threadpool(local_vlm_extract, req, request)
    finally:
        del data


# ---- DOCX 导出：复用现有导出函数，返回字节供 wx.request arraybuffer 接收 ----
class MiniExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_id: str = ""
    name: str = Field(default="", max_length=80)
    contact: str = Field(default="", max_length=160)
    email: str = Field(default="", max_length=80)
    school: str = Field(default="", max_length=80)
    age: str = Field(default="", max_length=80)
    politics: str = Field(default="", max_length=80)
    target_role: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=1200)
    education: str = Field(default="", max_length=1200)
    experiences: list[str] = Field(default_factory=list, max_length=20)
    skills: str = Field(default="", max_length=1200)
    projects: list[str] = Field(default_factory=list, max_length=20)
    certificates: list[str] = Field(default_factory=list, max_length=20)


@router.post("/api/mini/resume-export")
def mini_resume_export(request: Request, req: MiniExportRequest):
    if not auth.identity(auth.token_from(request)):
        return fail(401, "AUTH_REQUIRED", "请先登录后再导出")
    templates = _templates.store.list_enabled()
    first = (templates[0].get("meta") or {}) if templates else {}
    template_id = req.template_id or first.get("id") or ""
    if not template_id:
        return fail(404, "TEMPLATE_NOT_FOUND", "管理员尚未上传可用模板")
    payload = req.model_dump()
    payload["template_id"] = template_id
    try:
        export_req = ResumeExportRequest(**payload)
    except Exception:
        return fail(400, "INVALID_EXPORT_FIELDS", "简历字段不合法，已阻止导出")
    return resume_export(request, export_req)


# ---- 长任务提交 / 查询 ----
class MiniTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["coach_chat", "jtbd_evidence", "hybrid_search", "resume_polish"]
    payload: dict[str, Any] = Field(default_factory=dict)


@router.post("/api/mini/tasks")
def mini_task_submit(request: Request, req: MiniTaskRequest):
    if not auth.identity(auth.token_from(request)):
        return fail(401, "AUTH_REQUIRED", "请先登录")
    _clean_tasks()
    with _LOCK:
        if len(_TASKS) > 256:
            return fail(429, "RATE_LIMITED", "任务过多，请稍后再试")
        task_id = uuid.uuid4().hex
        _TASKS[task_id] = {
            "status": "queued", "stage": _STAGES[0], "result": None,
            "error": None, "created": time.time(),
        }
    _POOL.submit(_runner, task_id, req.kind, req.payload)
    return {"ok": True, "task_id": task_id, "status": "queued", "stages": list(_STAGES)}


@router.get("/api/mini/tasks/{task_id}")
def mini_task_status(request: Request, task_id: str):
    if not auth.identity(auth.token_from(request)):
        return fail(401, "AUTH_REQUIRED", "请先登录")
    _clean_tasks()
    with _LOCK:
        task = _TASKS.get(task_id)
        if not task:
            return fail(404, "TASK_NOT_FOUND", "任务不存在或已过期")
        return {
            "ok": True, "task_id": task_id, "status": task["status"],
            "stage": task["stage"], "result": task["result"], "error": task["error"],
        }
