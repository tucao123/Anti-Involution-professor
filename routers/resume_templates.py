#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""路由域：简历润色模板（4 个管理员写接口 + 1 个用户只读接口）。"""
from __future__ import annotations

import re
from typing import Annotated, Any
from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from .common import *  # noqa: F401,F403
import auth
import docx_template
import layout_plan
import phrase_cards
import privacy
import resume_templates as store
import skill_text

router = APIRouter()


class TemplateIdRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)


class TemplateToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=2, max_length=48)
    enabled: bool


_Line = Annotated[str, Field(max_length=1200)]


def _split_education(text: str) -> list[str]:
    """教育原文串按原版排版拆段：时间/学校/专业一行（制表位分列）+ 排名 + 课程。

    只按显式标记与正则切分原文，不补写、不改写；拆不出就整段保留，宁可一段也不丢字。
    第一段的制表符由模板里的原版制表位承载，和原件「时间\\t学校\\t专业」一致。
    """
    value = str(text or "").strip()
    if not value:
        return []
    # 排名：综测排名 5/121 / 专业排名：3/40
    rank = ""
    rank_match = re.search(r"(?:综测|专业|年级)?排名\s*[:：]?\s*[\d]+\s*/\s*[\d]+", value)
    if rank_match:
        rank = rank_match.group(0)
        value = value.replace(rank, "", 1).strip(" 　:：,，•·●▪\n\r\t")
    # 主修课程：整段留到段尾
    course = ""
    course_match = re.search(r"主修课程\s*[:：]?\s*(.+)$", value)
    if course_match:
        course = course_match.group(0)
        value = value[:course_match.start()].strip(" 　:：,，•·●▪\n\r\t")
    # 起止时间：2023.09-2027.06 / 2020年9月-2023年6月
    time_match = re.search(r"\d{4}[.\-/年]\s*\d{1,2}(?:月)?\s*[-—~至]\s*\d{4}[.\-/年]\s*\d{1,2}(?:月)?", value)
    first = ""
    if time_match:
        period = time_match.group(0)
        value = value.replace(period, "", 1).strip(" 　:：,，•·●▪\n\r\t")
        # 学校真名已随解析放行，不在导出期二次脱敏；只在学校名后补制表位。
        school = re.match(r"^(.{2,24}?(?:大学|学院|学校|职业技术学院))\s*(.+)$", value)
        first = "\t".join((period, school.group(1), school.group(2))) if school else period + "\t" + value
    elif value:
        first = value
    parts = [p for p in (first, rank, course) if p]
    return parts or [str(text)]


def _split_lines(text: str, *, sentences: bool = False) -> list[str]:
    """技能 / 荣誉按分隔符拆条；简介按句号拆句，每句一段。"""
    value = str(text or "").strip()
    if not value:
        return []
    pattern = r"(?<=[。！？!?])" if sentences else r"[\n、，,；;]+"
    return [item.strip() for item in re.split(pattern, value) if item.strip()]


class ResumeExportRequest(BaseModel):
    """导出字段白名单：逐字段限长，任何额外字段一律拒绝。"""
    model_config = ConfigDict(extra="forbid")
    template_id: str = Field(min_length=2, max_length=48)
    # 上限与解析端 local_vlm 的 coerce_identity / coerce_education 逐项对齐：
    # 解析能带回来的内容，导出边界不得再因限长拒绝或静默截断。
    name: str = Field(default="", max_length=80)
    contact: str = Field(default="", max_length=160)
    email: str = Field(default="", max_length=80)
    school: str = Field(default="", max_length=80)
    age: str = Field(default="", max_length=80)
    politics: str = Field(default="", max_length=80)
    target_role: str = Field(default="", max_length=80)
    summary: str = Field(default="", max_length=1200)
    education: str = Field(default="", max_length=1200)
    experiences: list[_Line] = Field(default_factory=list, max_length=20)
    skills: str = Field(default="", max_length=1200)
    projects: list[_Line] = Field(default_factory=list, max_length=20)
    certificates: list[_Line] = Field(default_factory=list, max_length=20)
    # 可选编排计划：服务端一律重新校验，绝不信任前端传来的 text / source_ref。
    layout_plan: dict[str, Any] = Field(default_factory=dict)


@router.get("/api/admin/resume-templates")
def admin_templates_list(request: Request):
    """管理员可读全部模板元信息（含停用）；DOCX 原件不下发。"""
    ident = auth.identity(auth.token_from(request))
    if not ident or ident.get("role") != auth.ROLE_ADMIN:
        return fail(403, "ADMIN_REQUIRED", "仅管理员可查看模板")
    return {"ok": True, "templates": store.list_all()}


@router.post("/api/admin/resume-templates/upload")
async def admin_templates_upload(file: UploadFile = File(...), id: str = Form(...),
                                 name: str = Form(...), description: str = Form(default=""),
                                 category: str = Form(default="自定义"),
                                 rank: int = Form(default=0), score: int = Form(default=0),
                                 enabled: str | None = Form(default=None)):
    """管理员上传 DOCX 模板：原件落盘，slots 由占位符自动推导（鉴权由全局中间件负责）。

    enabled 用 str 接收：multipart 里 bool 参数未传时 FastAPI/Pydantic 会错误地
    解析成 False（即便声明 default=True 或 bool|None）。手动区分「未传=启用」与
    「显式 false/0=停用」，避免上传后模板意外停用、用户侧看不到。
    """
    if enabled is None or str(enabled).strip().lower() not in ("false", "0", "no", "off"):
        enabled = True
    else:
        enabled = False
    if not (file.filename or "").lower().endswith(".docx"):
        return fail(400, "TEMPLATE_REJECTED", "只接受 .docx 模板文件")
    raw = await file.read(store._DOCX_MAX + 1)
    if len(raw) > store._DOCX_MAX:
        return fail(413, "TEMPLATE_TOO_LARGE", "DOCX 模板不能超过 5 MiB")
    try:
        meta = store.save_docx({"id": id, "name": name, "description": description,
                                "category": category, "rank": rank, "score": score,
                                "enabled": enabled}, raw)
    except store.TemplateRejected as exc:
        return fail(400, "TEMPLATE_REJECTED", str(exc))
    privacy.audit("resume_template_upload", record_id=meta["id"], detail="管理员上传 DOCX 模板")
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
    """用户侧只读：只返回已启用模板元信息，DOCX 原件不下发。"""
    return {"ok": True, "templates": store.list_enabled()}


@router.post("/api/resume-export")
def resume_export(request: Request, req: ResumeExportRequest):
    """结构化字段进服务端内存，填入 DOCX 模板后立即返回字节；不落盘、不记字段、不外发。"""
    ident = auth.identity(auth.token_from(request))
    if not ident:
        return fail(401, "AUTH_REQUIRED", "请先登录后再导出")
    rec = store.read(req.template_id)
    if not rec or not rec["meta"].get("enabled"):
        return fail(404, "NOT_FOUND", "模板不存在或已停用")
    raw = store.read_docx(req.template_id)
    if raw is None:
        return fail(404, "TEMPLATE_FILE_MISSING", "模板原件缺失，请联系管理员重新上传")
    try:
        # 单块字段在导出边界拆成多段：教育四行分明、技能 / 荣誉逐条、简介逐句，
        # 复用 docx_template 的列表展开；只切原文、不改字、不编造。空章节再按内容隐藏。
        fields = req.model_dump()
        plan = fields.pop("layout_plan", {}) or {}
        # 旧前端只传组合联系方式：模板有 {{email}} 才拆，手机号仍占 {{contact}}；
        # 模板只有 {{contact}} 时保留整串，否则邮箱会被静默丢掉。
        template_slots = set(docx_template.scan(raw))
        if fields.get("contact") and not fields.get("email") and "email" in template_slots:
            parts = re.split(r"\s*[/，,；;]\s*", str(fields["contact"]))
            mail = next((p.strip() for p in parts if "@" in p), "")
            if mail:
                fields["email"] = mail[:80]
                fields["contact"] = " / ".join(p.strip() for p in parts
                                                if p.strip() and "@" not in p)[:120]
        # 字段补齐闸门（P0）：先清洗所有槽位里的 ... / 无 / 纯标点，再按模板真实槽位校验。
        # 内容槽位全空就阻断导出，不生成一份空简历；只提示缺什么，绝不替用户补字。
        fields = skill_text.normalize_fields(fields)
        # 技能闸门：占位符不算技能；技能没解析出来时，只从用户自己的经历 / 项目 / 简介
        # 里确定性回填明确出现的技术名词，不读岗位、不按 JD 推断。
        # 回填必须在字段补齐校验之前，否则「技能占位符 + 原文有技术栈」会被误判为空简历。
        skills = skill_text.normalize_skills(fields["skills"])
        if not skills:
            skills = "、".join(skill_text.extract_tech_stack(
                [req.experiences, req.projects, req.summary]))
        # 保留未压缩的技能原文：模板若没有 {{skills}} 槽位，导出引擎会把技能
        # 补成独立章节，那时要用完整文本（分层描述不能被 focus 砍成碎片）。
        skills_full = skills
        # 只要重点：剔除泛化大类（如「SQL 与数据库」），只留具体技术名词并限量。
        # 技能在模板槽位里占一行（顿号连接）；缺槽位时走上面的完整原文补章。
        skills = skill_text.focus_skills(skills, limit=12)
        fields["skills"] = skills
        missing = skill_text.missing_fields(fields, template_slots)
        if missing:
            return fail(400, "EMPTY_RESUME_FIELDS",
                        "请至少填写一项真实简历内容（%s）；占位符与空值不会写进 DOCX。" %
                        "、".join(missing))
        fields["education"] = _split_education(fields["education"])
        fields["summary"] = _split_lines(fields["summary"], sentences=True)
        fields["certificates"] = _split_lines("、".join(fields["certificates"]))
        # 有合法计划就优先用计划拆段（有 agent 编排结果时按计划走）；
        # 计划非法 / 闸门不通过 / 没带计划，一律沿用上面的确定性拆段，导出不受影响。
        if plan and str(plan.get("version") or "") == layout_plan.VERSION:
            # 事实闸门对照润色后的原文（请求原始字符串），不能用已拆段的列表当基准。
            source_fields = {"summary": req.summary,
                             "skills": skills,
                             "experiences": req.experiences, "target_role": req.target_role}
            sections, _status, report = layout_plan.validate_plan(
                plan, source_fields, phrase_cards.enabled_cards())
            if report["items_fallback"] or report["sections_dropped"]:
                privacy.audit("resume_layout_export_gate", detail="GATE_" + _status.upper())
            if sections:
                fields = layout_plan.layout_plan_to_fields(sections, fields)
        before = docx_template.component_counts(raw)
        filled = docx_template.render(raw, fields, hide_empty=True)
        # 通用补章：模板没有槽位、但用户真的填了内容的章节追加到文末。
        # 典型场景：blue_photo_free 模板无 {{skills}}，技能此前会被静默丢弃。
        # 技能用未 focus 的完整原文（保留「掌握X：熟练掌握…；熟悉…」分层描述）。
        appendix_fields = dict(fields)
        appendix_fields["skills"] = skills_full
        filled = docx_template.append_missing_sections(filled, appendix_fields, template_slots)
        # 字体约束：正文统一 11pt、加粗行标题 12pt（中文黑体 / 西文 Times New Roman）。
        # 大标题与黑底章节卡片保留模板原样；补章技能的 Times New Roman 错字体在此纠正。
        filled = docx_template.unify_typography(filled)
        # 组件保真闸门：任何简历 / 模板组合若把分隔线、装饰图吞掉，宁可拒绝交付也不出畸形文件。
        after = docx_template.component_counts(filled)
        if any(after.get(key, 0) < count for key, count in before.items()):
            privacy.audit("resume_export_component_gate", record_id=req.template_id,
                          detail="COMPONENT_LOST %s -> %s" % (before, after))
            return fail(503, "TEMPLATE_COMPONENT_LOST", "模板版式组件在填充时丢失，已阻止导出")
    except docx_template.DocxUnavailable:
        return fail(503, "DOCX_UNAVAILABLE", "服务端 DOCX 组件不可用，未生成任何文件")
    privacy.audit("resume_export", record_id=req.template_id, detail="内存填充导出")
    # 统一命名为「用户名简历.docx」；只做本地文件名清洗，姓名不进审计与日志。
    safe_name = re.sub(r'[\\/:*?"<>|\r\n]', "", (req.name or "").strip())[:40] or "用户"
    from urllib.parse import quote
    display = quote((safe_name + "简历.docx").encode("utf-8"))
    return Response(
        content=filled,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=resume.docx; filename*=UTF-8''" + display,
                 "Cache-Control": "no-store"},
    )
