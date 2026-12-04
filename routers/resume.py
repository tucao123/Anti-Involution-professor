#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由域：简历解析与本地 VLM（拆分自 server.py，行为保持一致）。"""
from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from .common import *  # noqa: F401,F403
import phrase_cards
import layout_plan
import resume_llm
import skill_text
from .common import (_optional, _metrics, _set_session_cookie, _require_identity,
                     _privacy_identity, _privacy_owns, _need)  # noqa: F401

router = APIRouter()

_RESUME_LLM_ERRORS = {
    "USER_LLM_NOT_CONFIGURED": (400, "请先在个人中心配置大模型 API，或切换到本机模型"),
    "OUTBOUND_CONSENT_REQUIRED": (403, "请勾选本次外发同意；仅发送去标识化后的简历正文"),
    "API_IMAGE_UNSUPPORTED": (400, "图片解析请切换到本机模型，或改用 PDF / DOCX / 粘贴文本"),
    "DEIDENT_FAILED": (400, "去标识化未通过，内容未外发；请检查后重试"),
    "MODEL_MODE_INVALID": (400, "模型模式不合法"),
}


def _resume_llm_failure(exc: resume_llm.ResumeLLMError):
    """只回错误码与提示，绝不回显上游响应、密钥或正文。"""
    code = str(exc)
    status, message = _RESUME_LLM_ERRORS.get(code, (502, "模型调用未成功：%s，可重试或切换到本机模型" % code))
    return fail(status, code, message)


def _resume_connection(request: Request, mode: str | None):
    """只有 api 模式才取用户自带配置；没有时由适配层按过渡开关决定是否用项目方 API。"""
    if mode != "api":
        return None
    ident = auth.identity(auth.token_from(request))
    if not ident:
        return None
    try:
        user_llm.validate_endpoint(str((user_llm.get(ident["sub"]) or {}).get("base_url") or ""))
    except user_llm.UserLLMError:
        return None
    return user_llm.get(ident["sub"])


@router.post("/api/local-vlm/extract")
def local_vlm_extract(req: LocalVLMExtractRequest, request: Request):
    """统一解析入口：图片 / PDF / DOCX / 文本按所选模式做语义抽取。
    本地模式全本地不出网；线上模式只发去标识化字段，回包在本地回填单位 / 学校名。
    输出过 PII + 画像词双闸门，命中即整批拒绝。"""
    import base64 as _b64

    file_bytes: bytes = b""
    raw_text = ""
    payload: dict[str, Any] = {}
    resume_skills = ""
    try:
        if req.mode == "image":
            if not req.image_base64:
                return fail(400, "IMAGE_MISSING", "未提供图片数据")
            payload = {"image_base64": req.image_base64, "image_mime": req.image_mime}
            task = "resume_extract_image"
        elif req.mode == "file":
            # PDF / DOCX：内存解码 + 文本提取，绝不落盘；文本再交本机模型做语义抽取
            name = req.file_name or ""
            ext = resume_parse._ext(name)
            if ext not in ("pdf", "docx") or not req.file_base64:
                return fail(400, "FILE_TYPE_NOT_ALLOWED", "仅支持 pdf / docx 文件")
            try:
                file_bytes = _b64.b64decode(req.file_base64, validate=True)
            except Exception:
                return fail(400, "FILE_DECODE_FAILED", "文件内容无法解码")
            if not file_bytes or len(file_bytes) > 10 * 1024 * 1024:
                return fail(413, "FILE_SIZE_INVALID", "文件需在 1 B – 10 MiB 之间")
            try:
                resume_parse._check_magic(ext, file_bytes)
                raw_text = resume_parse._extract_text(ext, file_bytes)
            except resume_parse.ResumeRejected as exc:
                return fail(400, str(exc), "文件不合规或无法提取文本")
            if not raw_text.strip():
                return fail(400, "NO_TEXT_EXTRACTED", "未提取到可解析文本")
            payload = {"resume_text": raw_text[:12000]}
            task = "resume_extract_text"
        else:
            if not req.text or len(req.text.strip()) < 12:
                return fail(400, "NO_TEXT_EXTRACTED", "至少提供 12 字的简历 / JD 文本")
            raw_text = req.text.strip()
            payload = {"resume_text": raw_text}
            task = "resume_extract_text"
        result = resume_llm.run(
            task, payload, mode=req.model_mode,
            connection=_resume_connection(request, req.model_mode),
            consent=req.outbound_consent, auto_fallback=req.auto_fallback)
        data = result["data"]
        profile = local_vlm.coerce_profile(data)
        # 身份/自述字段独立通道：只回到本机浏览器输入框，不进画像、不落盘、不向量化。
        identity = local_vlm.coerce_identity(data, raw_text=raw_text)
        # 教育细节同样只回填输入框；画像继续只留学历层次，学校 / 课程不进画像。
        education_local = local_vlm.coerce_education(data)
        # 解析框可见技能：模型原词 + 用户原文明示技术名词。
        # 画像大类（如「SQL 与数据库」）在 focus 中被剔除，避免技能框为空只剩占位符。
        parsed_skill_items = [str(x) for x in (data.get("skills") or []) if isinstance(x, str)]
        parsed_skill_items += [s.get("name", "") for s in (profile.get("skill_areas") or [])
                               if isinstance(s, dict)]
        skill_sources = [raw_text, identity.get("summary", ""),
                         *(profile.get("work_context") or []),
                         *(profile.get("project_context") or [])]
        resume_skills = skill_text.resume_visible_skills(parsed_skill_items, skill_sources)
        # 解析会话：服务端保留已过闸门的岗位字段作为润色基准，前端字段只作用户编辑覆盖。
        # 个人概述 / 身份字段按既定边界只留浏览器，不进会话。
        def _lines(items):
            return [str(x).replace("\n", " ").strip()[:1200]
                    for x in list(items or [])[:20] if str(x).strip()]

        works = _lines(profile.get("work_context") or [])
        projects = _lines(profile.get("project_context") or [])
        if not works and not projects:
            works = _lines(profile.get("experience_context") or [])
        polish_sid = resume_parse.save_polish_source({
            "target_role": profile.get("target_role") or profile.get("job_title_hint") or "",
            "experiences": works,
            "skills": resume_skills,
        })
        # 项目漏项不静默：按原文里的「项目简介 / 项目名称」标记核对，少了就明示。
        expected = len(re.findall(r"项目简介[:：]|项目名称[:：]", raw_text))
        actual = len(profile.get("project_context") or [])
        parse_warnings = ([f"原文约 {expected} 个项目，只识别 {actual} 个，请核对是否漏项并手动补充"]
                          if expected > actual else [])
    except resume_llm.ResumeLLMError as exc:
        privacy.audit("resume_llm_failed", detail=str(exc))
        return _resume_llm_failure(exc)
    except local_vlm.LocalVLMUnavailable as exc:
        code = str(exc)
        privacy.audit("local_vlm_unavailable", detail=code)
        return fail(503, code, local_vlm.unavailable_message(code))
    except job_info.JobInfoRejected:
        privacy.audit("local_vlm_output_rejected", detail="PII_OR_PROFILING")
        return fail(400, "OUTPUT_CONTAINS_PERSONAL_OR_PROFILING_DATA",
                    "模型输出含个人信息或画像语义，已整批拒绝")
    finally:
        raw_text = ""
        file_bytes = b""
        payload = {}
        req.image_base64 = None
        req.file_base64 = None
    return {
        "ok": True,
        "session_id": polish_sid,   # 润色复用解析会话；仅含岗位字段，不含原文 / 身份信息
        "engine": "resume-llm",
        "model": (result["llm_status"].get("api", {}).get("model") if result["model_mode"] == "api"
                  else local_vlm.model_name()),
        "model_mode": result["model_mode"],
        "fallback_reason": result["fallback_reason"],
        "llm_status": result["llm_status"],
        "data_leaves_device": result["model_mode"] == "api",
        "job_profile": profile,
        "resume_identity": identity,
        "resume_education": education_local,
        # 解析出的技能：只取重点具体名词、一行顿号连接，仅回填润色页技能框；
        # 画像 skill_areas 仍保留粗粒度类别（洞察对齐用），两者职责分开。
        "resume_skills": resume_skills,
        "parse_warnings": parse_warnings,
        "data_minimization": job_info.POLICY,
        "retention": {"raw_text": "none", "image": "none", "file": "none",
                      "derived_profile_ttl_s": 0, "identity": "browser-only-in-memory",
                      "education_detail": "browser-only-in-memory"},
        "note": ("本次由%s完成识别；图片 / 文件 / 原文不落盘、不入库；"
                 "画像字段已过个人信息与画像语义双校验；姓名 / 联系方式 / 个人简介仅回填本机输入框，"
                 "不进画像、不入库。请核对结果后再使用。" %
                 (("项目方 API（过渡阶段，正式部署将改为你自己的 API）"
                   if result["llm_status"].get("api", {}).get("credential") == "owner"
                   else "你配置的线上 API")
                  + "（仅发去标识化正文，单位 / 学校名回包后本地回填）"
                  if result["model_mode"] == "api" else "本机模型（全程不出网）")),
    }

_Line = Annotated[str, Field(max_length=1200)]


class ResumePolishRequest(BaseModel):
    """字段已在浏览器本地脱敏（姓名 / 电话 / 邮箱换成占位符）后才允许提交。"""
    model_config = ConfigDict(extra="forbid")
    target_role: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=1200)
    experiences: list[_Line] = Field(default_factory=list, max_length=20)
    skills: str = Field(default="", max_length=1200)
    selected: list[dict[str, Any]] = Field(default_factory=list, max_length=8)
    # 深度编排开关：默认关闭，走影子模式（只给计划、不改导出）。
    deep_layout: bool = False
    # 模型模式：缺省 local 保持旧调用兼容；api 为用户自带 API，需逐次同意外发。
    model_mode: Literal["api", "local"] | None = None
    outbound_consent: bool = False
    auto_fallback: bool = False
    # 解析→润色复用：带 session_id 时服务端用解析结构化字段做基准；
    # session_overrides 列出用户手动改过的字段，其余不一致视为前端与解析结果漂移。
    session_id: str | None = Field(default=None, max_length=64)
    session_overrides: list[str] = Field(default_factory=list, max_length=8)


# ---- 事实串味闸门：只抓数字 / 英文专名 / 引号专名，中文通用表达不算事实 ----
_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|％|倍|年|月|日|元|万|w|k|K)?")
_CN_NUM_UNIT = re.compile(r"([零〇一二三四五六七八九十百千万两]+)\s*(年|月|日|次|项|个|倍|%|％|元|万)")
_EN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.]*")
_QUOTED_RE = re.compile(r"[“「『《]([^”」』》]{1,40})[”」』》]")
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_number(core: str) -> str:
    core = str(core or "")
    if core == "十":
        return "10"
    if "十" in core:
        left, right = core.split("十", 1)
        tens = _CN_DIGITS.get(left, 1)
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return str(tens * 10 + ones)
    return str(_CN_DIGITS.get(core, core))


def _fact_tokens(text: str, *, proper_only: bool = False) -> set[str]:
    """source 收全部英文词防大小写误判；输出只抓大写开头专名，小写的普通改写词不算新事实。"""
    s = str(text or "")
    out: set[str] = set()
    for m in _NUM_RE.finditer(s):
        out.add("NUM:" + re.sub(r"\s+", "", m.group(0)).lower())
    for m in _CN_NUM_UNIT.finditer(s):
        out.add("NUM:" + _cn_number(m.group(1)) + m.group(2))
    for m in _EN_RE.finditer(s):
        token = m.group(0)
        # Python+MySQL 这类复合写法与分写的 Python / MySQL 视作同一批事实，
        # 否则改写时用 + 连接会被判成凭空新增专名而整批拒绝。
        for piece in local_vlm._plus_split(token):
            if proper_only and not (piece[0].isupper() and
                                    piece.lower() not in local_vlm.FACT_COMMON):
                continue
            out.add("EN:" + piece.lower())
    for m in _QUOTED_RE.finditer(s):
        value = m.group(1).strip()
        if value:
            out.add("QUOTE:" + value)
    return out


def _flatten_texts(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _flatten_texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _flatten_texts(item)


def _fact_drift(inputs: Any, polished: Any) -> list[str]:
    """输出里出现输入没有的事实令牌即拒绝；中文通用词不参与判定。"""
    source: set[str] = set()
    result: set[str] = set()
    for text in _flatten_texts(inputs):
        source |= _fact_tokens(text)
    for text in _flatten_texts(polished):
        result |= _fact_tokens(text, proper_only=True)
    return sorted(token.split(":", 1)[-1] for token in result - source)


_SLOT_RE = re.compile(r"〔[^〕]{1,12}〕")


def _pattern_score(text: str, pattern: str) -> float:
    """骨架相似度：按句式里非槽位片段在文本中的有序命中率判定，不做语义改写。"""
    normalize = lambda s: re.sub(r"\s+", "", str(s or "")).replace(",", "，")
    parts = [normalize(part) for part in _SLOT_RE.split(pattern)]
    parts = [part for part in parts if len(part) >= 1]
    if len(parts) < 2:
        return 0.0
    body = normalize(text)
    cursor = 0
    hit = 0
    for part in parts:
        found = body.find(part, cursor)
        if found < 0:
            continue
        hit += 1
        cursor = found + len(part)
    return hit / len(parts) if hit >= 2 else 0.0


def _card_attribution(sections: list[dict[str, Any]] | None,
                      matched: list[dict[str, Any]],
                      polished: dict[str, Any] | None = None) -> tuple[list[str], dict[str, str]]:
    """采纳口径：agent 声明优先；空缺时按句式相似度做事后归因，并标注来源。

    4B 常整段漏掉 layout_plan，所以事后归因同时看通过闸门后的润色文本；
    这不改导出版式，只回答「这段话术骨架是否真的被采用」。
    """
    by: dict[str, str] = {}
    for section in sections or []:
        for item in section.get("items") or []:
            for card_id in item.get("used_cards") or []:
                by.setdefault(card_id, "agent")
    candidates = {str(c.get("id") or ""): c for c in matched
                  if isinstance(c, dict) and str(c.get("id") or "")}
    texts: list[str] = []
    for section in sections or []:
        for item in section.get("items") or []:
            texts.append(str(item.get("text") or ""))
    for value in (polished or {}).values():
        texts.extend([str(item) for item in value] if isinstance(value, (list, tuple)) else [str(value)])
    for text in texts:
        if not text.strip():
            continue
        for card_id, card in candidates.items():
            if card_id in by:
                continue
            score = _pattern_score(text, str(card.get("pattern") or ""))
            if score >= 0.5:
                by[card_id] = "inferred"
    return list(by), by


@router.post("/api/resume-polish")
def resume_polish(req: ResumePolishRequest, request: Request):
    """按所选模式润色；两种模式共用后面的事实 / 话术 / 编排闸门。"""
    fields = {"target_role": req.target_role, "summary": req.summary,
              "experiences": list(req.experiences), "skills": req.skills,
              "selected": list(req.selected)}
    # 解析→润色：服务端以解析会话里的结构化字段为基准，前端只传用户手动编辑的覆盖。
    # 身份 / 个人概述按既定边界不进会话，仍走浏览器提交的脱敏值。
    if req.session_id:
        base = resume_parse.get_polish_source(req.session_id)
        if base is None:
            return fail(410, "POLISH_SESSION_EXPIRED", "解析会话已过期，请重新解析后再润色")
        overrides = set(req.session_overrides or [])
        labels = {"target_role": "求职意向", "experiences": "工作 / 项目经历", "skills": "技能"}
        for key in ("target_role", "experiences", "skills"):
            original = base.get(key)
            if not original or key in overrides:
                continue
            incoming = fields[key]
            if incoming and incoming != original:
                privacy.audit("resume_polish_session_drift", detail=key)
                return fail(409, "POLISH_SESSION_MISMATCH",
                            "解析会话中的%s与提交内容不一致，请重新解析或确认手动修改" % labels[key])
            fields[key] = original
        privacy.audit("resume_polish_session_reused", req.session_id,
                      "fields=%d overrides=%d" % (len(base), len(overrides)))
    # 匹配扩维：岗位与技能同样能命中范式，不只是经历文本。召回只用于 few-shot，不等于采纳。
    matched = phrase_cards.match(list(fields["experiences"]) +
                                 [fields["target_role"], fields["skills"]], limit=3)
    recalled_cards = [c["id"] for c in matched]
    payload = {"target_role": fields["target_role"], "summary": fields["summary"],
               "experiences": fields["experiences"], "skills": fields["skills"],
               "selected": fields["selected"],
               "phrase_examples": phrase_cards.format_examples(matched)}
    if req.deep_layout:
        # 深度编排：带上卡 id 与契约提示词，让 agent 输出带 source_ref 的布局计划。
        payload["deep_layout"] = True
        payload["cards"] = [{"id": c["id"]} for c in matched]
    if privacy.scan_pii(payload):
        privacy.audit("resume_polish_rejected", detail="PII_IN_PAYLOAD")
        return fail(403, "PII_BLOCKED", "内容含个人信息或联系方式，请先在浏览器本地脱敏")
    try:
        result = resume_llm.run(
            "resume_layout_plan" if req.deep_layout else "resume_polish", payload,
            mode=req.model_mode,
            connection=_resume_connection(request, req.model_mode),
            consent=req.outbound_consent, auto_fallback=req.auto_fallback)
        data = result["data"]
    except resume_llm.ResumeLLMError as exc:
        privacy.audit("resume_llm_failed", detail=str(exc))
        return _resume_llm_failure(exc)
    except local_vlm.LocalVLMUnavailable as exc:
        code = str(exc)
        privacy.audit("resume_polish_unavailable", detail=code)
        return fail(503, code, local_vlm.unavailable_message(code))
    polished = data.get("polished") or {}
    diagnostics = data.get("diagnostics") or []
    raw_plan = data.get("layout_plan") if req.deep_layout else None
    if privacy.scan_pii({"polished": polished, "diagnostics": diagnostics,
                         "layout_plan": raw_plan}):
        privacy.audit("resume_polish_output_rejected", detail="PII_IN_OUTPUT")
        return fail(400, "OUTPUT_CONTAINS_PERSONAL_DATA", "模型输出含个人信息，已整批拒绝")
    if len(polished.get("experiences") or []) != len(fields["experiences"]):
        return fail(400, "POLISH_COUNT_MISMATCH", "经历条数与输入不一致，已拒绝该结果")
    source_fields = {"summary": fields["summary"], "experiences": fields["experiences"],
                     "skills": fields["skills"], "target_role": fields["target_role"],
                     "selected": fields["selected"]}
    if _fact_drift(source_fields, polished):
        # 只记动作，绝不记差集内容 / 字段值，避免把幻觉事实写进审计。
        privacy.audit("resume_polish_fact_drift", detail="FACT_DRIFT")
        return JSONResponse(
            content={
                "ok": False,
                "error": "FACT_DRIFT",
                "message": "本次润色结果含原文没有的事实，已拦截；仅保留诊断，请按诊断清单补充信息后重试。",
                "polished": {"summary": fields["summary"],
                             "experiences": list(fields["experiences"]),
                             "skills": fields["skills"]},
                "diagnostics": diagnostics,
                "note": "已拦截事实串味，未采用模型润色文本。",
                "recalled_cards": recalled_cards, "applied_cards": [], "applied_by": {},
                "phrases_used": [],
                "layout_plan": {"version": layout_plan.VERSION, "sections": []},
                "layout_status": "fallback",
                "model_mode": result["model_mode"],
                "fallback_reason": result["fallback_reason"],
                "llm_status": result["llm_status"],
            },
            status_code=400,
        )
    # 内容编排计划：只有打开深度编排才校验并采纳；默认影子模式只给空计划，导出走旧链路。
    # 闸门失败一律回退，不覆盖 polished —— 不牺牲当前稳定结果。
    layout_status = "shadow"
    plan_sections: list[dict[str, Any]] | None = None
    if req.deep_layout and data.get("layout_plan"):
        plan_sections, layout_status, report = layout_plan.validate_plan(
            raw_plan, source_fields, phrase_cards.enabled_cards())
        if report["items_fallback"] or report["sections_dropped"]:
            privacy.audit("resume_layout_gate", detail="GATE_" + layout_status.upper())
    applied_cards, applied_by = _card_attribution(plan_sections, matched, polished)
    return {"ok": True, "engine": "resume-llm",
            "model": (result["llm_status"].get("api", {}).get("model") if result["model_mode"] == "api"
                      else local_vlm.model_name()),
            "model_mode": result["model_mode"],
            "fallback_reason": result["fallback_reason"],
            "llm_status": result["llm_status"],
            "data_leaves_device": result["model_mode"] == "api", "polished": polished,
            "diagnostics": diagnostics, "note": data.get("note") or "",
            "recalled_cards": recalled_cards, "applied_cards": applied_cards,
            "applied_by": applied_by, "phrases_used": applied_cards,
            "layout_plan": {"version": layout_plan.VERSION, "sections": plan_sections or []},
            "layout_status": layout_status,
            "retention": {"raw_text": "none", "generated_file": "none"}}


@router.get("/api/local-vlm/status")
def local_vlm_status():
    return local_vlm.status()


@router.get("/api/resume/model-status")
def resume_model_status(request: Request):
    """润色页双模式就绪状态；只回配置有无与本机状态，不含密钥或简历正文。"""
    ident = auth.identity(auth.token_from(request))
    return resume_llm.status(ident["sub"] if ident else None)

@router.get("/api/resume/consent")
def resume_consent_notice():
    return resume_parse.consent_notice()

@router.post("/api/resume/delete")
def resume_delete(req: ResumeSessionRequest):
    return resume_parse.delete(req.session_id)

@router.post("/api/resume/parse")
async def resume_parse_endpoint(file: UploadFile = File(...), cloud_enrich: bool = False,
                                cloud_ack: bool = False,
                                third_party_notice_ack: bool = False):
    """B1：只返回粗粒度岗位信息；文件与原文不落盘、不留存。"""
    data = await file.read()
    filename = file.filename or ""
    try:
        # 解析含同步文件解码 / 可选云端 enrich，放线程池避免阻塞事件循环
        return await run_in_threadpool(resume_parse.parse, filename, data, cloud_ack,
                                       third_party_notice_ack, cloud_enrich)
    except resume_parse.ResumeRejected as exc:
        code = str(exc)
        if code.startswith("APPROVAL_GATE_CLOSED"):
            return fail(403, "APPROVAL_GATE_CLOSED", "B1 回执或双闸门未通过，未解析任何内容")
        if code == "SEPARATE_CONSENT_REQUIRED":
            return fail(403, code, "云端解析需逐次单独告知同意（cloud_ack + third_party_notice_ack）")
        if code == "FILE_SIZE_INVALID":
            return fail(413, code, "文件大小需在 1 B – 3 MiB 之间")
        msg = {
            "FILE_TYPE_NOT_ALLOWED": "仅允许 pdf / docx",
            "FILE_MAGIC_MISMATCH": "文件内容与扩展名不符，已拒绝",
            "NOT_A_DOCX": "不是有效的 docx 文件",
            "PDF_BACKEND_UNAVAILABLE": "本地 PDF 解析依赖未安装，未上传任何内容",
            "PDF_PARSE_FAILED": "PDF 无法解析，未留存任何内容",
            "DOCX_PARSE_FAILED": "DOCX 无法解析，未留存任何内容",
            "NO_TEXT_EXTRACTED": "未提取到可解析文本",
            "OUTPUT_CONTAINS_PERSONAL_OR_PROFILING_DATA": "输出中检出个人信息或画像语义，整批拒绝",
        }.get(code, "文件不符合要求")
        return fail(400, code, msg)
    finally:
        del data

@router.post("/api/resume/parse-text")
def resume_parse_text(req: ResumeTextRequest, request: Request):
    """历史入口：简历文本薄封装到统一解析入口，不再返回残缺的半套 schema。

    以前这里只回 job_profile，前端按 resume_identity 回填时姓名字段全空，
    且自我评价会被塞进 experience_context。purpose='jd' 不是简历，保留旧的
    确定性岗位抽取（JD 不该回填身份字段）。
    """
    if req.purpose == "jd":
        try:
            return resume_parse.parse_text(req.text, req.purpose)
        except resume_parse.ResumeRejected as exc:
            code = str(exc)
            if code == "NO_TEXT_EXTRACTED":
                return fail(400, code, "未提取到可解析文本")
            if code == "OUTPUT_CONTAINS_PERSONAL_OR_PROFILING_DATA":
                return fail(400, code, "输出中检出个人信息或画像语义，整批拒绝")
            return fail(400, code, "文本解析失败")
    return local_vlm_extract(
        LocalVLMExtractRequest(mode="text", text=req.text[:12000], model_mode="local"),
        request)

@router.get("/api/resume/status")
def resume_status():
    return resume_parse.status()

@router.post("/api/resume/withdraw")
def resume_withdraw(req: ResumeSessionRequest):
    return resume_parse.withdraw(req.session_id)
