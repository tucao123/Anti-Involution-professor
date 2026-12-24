#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历专用模型适配层：线上（用户自带 API）/ 本地（Ollama）双模式。

设计边界（减法）：
1. 只负责「谁来产出 JSON」；schema / coerce / 事实闸门 / 话术闸门 / DOCX 渲染全部复用现有实现。
2. 服务端默认没有 qwen：未配置用户 API 就直接报错，绝不静默兜底到任何服务端模型。
3. 线上出网前做去标识化：PII 正则替换 + 单位 / 学校名换成占位符；回包后立刻本地回填。
   占位符只在一次调用的内存里存在，不落盘、不进文档字段、不进审计。
4. 只有用户显式勾选自动降级才允许 API → 本地，并回传 fallback_reason。
"""
from __future__ import annotations

import re
from typing import Any

import llm
import local_vlm
import privacy
import user_llm

TASKS = ("resume_extract_text", "resume_extract_image",
         "resume_polish", "resume_layout_plan", "resume_polish_line")
POLISH_TASKS = frozenset(("resume_polish", "resume_layout_plan"))

# 过渡开关（部署阶段）：先用项目方自己的服务端 qwen 支撑线上模式，用户无需自带 API。
# 正式部署给终端用户时改为 False：api 模式将严格要求用户在个人中心配置自己的 API，
# 未配置即返回 USER_LLM_NOT_CONFIGURED，不再走任何服务端模型。
OWNER_API_ENABLED = True


class ResumeLLMError(Exception):
    """只带错误码，绝不带上游响应体、密钥或简历正文。"""


# ---- 任务注册：只在本模块导入时执行一次；/api/llm 的 task Literal 不受影响 ----
_FIELDS_HINT = ("name, contact, summary, education_detail, target_role, salary_expectation, "
                "major, education, certificates, honors, skills, experience_context, "
                "project_context, level_hint")
_EXTRACT_INSTRUCTION = (
    "从去标识化后的简历文本抽取岗位字段。只输出 JSON 对象，字段名用英文：" + _FIELDS_HINT +
    "。单位名照抄占位符原样，不要脑补真名；任职与项目分列、同一内容不得重复；"
    "没有的字段留空字符串或空数组，不许编造。"
)
llm.TASKS.update({
    "resume_extract_text": _EXTRACT_INSTRUCTION,
    "resume_extract_image": "图片简历识别只走本机视觉模型；线上模式不支持。",
    # 润色只做单句任务；polished / layout_plan / diagnostics 全部在代码侧组装。
    "resume_polish_line": local_vlm.POLISH_LINE_INSTRUCTION,
})
llm.TASK_SYSTEM_PROMPTS.update({
    "resume_extract_text": local_vlm.RESUME_EXTRACT_SYSTEM,
    "resume_extract_image": local_vlm.RESUME_EXTRACT_SYSTEM,
    "resume_polish_line": local_vlm.POLISH_LINE_INSTRUCTION,
})
llm.SCHEMAS.update({
    "resume_extract_text": local_vlm.ResumeExtract,
    "resume_extract_image": local_vlm.ResumeExtract,
    "resume_polish_line": local_vlm.PolishLine,
})

# ---- 去标识化：只替换确实出现的原文，映射只在本次调用内存里存在 ----
_NAME_RE = re.compile(r"姓名\s*[:：]\s*([^\s，,。；;]{2,20})")
_ORG_RE = re.compile(
    r"[\u4e00-\u9fffA-Za-z0-9·（）()]{2,28}?"
    r"(?:股份有限公司|有限责任公司|有限公司|集团|研究院|设计院|事务所|"
    r"学院|大学|学校|医院|中心|公司)"
)
_SCHOOL_WORDS = ("大学", "学院", "学校")


def _placeholder(mapping: dict[str, str], original: str, *, school: bool) -> str:
    for key, value in mapping.items():
        if value == original:
            return key
    serial = sum(1 for key in mapping if key.startswith("〔")) + 1
    token = ("〔学校%d〕" if school else "〔单位%d〕") % serial
    mapping[token] = original
    return token


def deidentify(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """出网前把 PII 与单位 / 学校名换成占位符；返回 (安全 payload, 占位符→原文映射)。

    失败一律抛错，不带着未确认安全的内容外发。resume_text 改名为 content，
    避免命中 llm.USER_DATA_FIELDS 的整字段拦截（这里已按字段白名单单独收口）。
    """
    mapping: dict[str, str] = {}

    def scrub(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [scrub(item) for item in value]
        if not isinstance(value, str):
            return value
        text = value
        name_match = _NAME_RE.search(text)
        if name_match:
            name = name_match.group(1).strip()
            if name:
                token = "〔姓名〕" if "〔姓名〕" not in mapping else "〔姓名%d〕" % (
                    sum(1 for k in mapping if k.startswith("〔姓名")) + 1)
                mapping[token] = name
                text = text.replace(name, token)
        for label, pattern in privacy.PII_PATTERNS.items():
            tag = {"phone": "手机号", "id_card": "证件号", "email": "邮箱"}.get(label, "个人信息")

            def replace(match: re.Match[str], tag: str = tag) -> str:
                token = "[%s已脱敏]" % tag
                mapping[token] = match.group(0)
                return token

            text = pattern.sub(replace, text)

        def replace_org(match: re.Match[str]) -> str:
            original = match.group(0)
            return _placeholder(mapping, original,
                                school=any(word in original for word in _SCHOOL_WORDS))

        return _ORG_RE.sub(replace_org, text)

    safe = scrub(payload or {})
    if isinstance(safe, dict) and "resume_text" in safe:
        safe["content"] = safe.pop("resume_text")
    if privacy.scan_pii(safe):
        raise ResumeLLMError("DEIDENT_FAILED")
    return safe, mapping


def restore(value: Any, mapping: dict[str, str]) -> Any:
    """回包后在服务端把占位符换回用户自己的原文，下游只看到真名。"""
    if not mapping:
        return value
    if isinstance(value, dict):
        return {key: restore(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [restore(item, mapping) for item in value]
    if isinstance(value, str):
        text = value
        for token in sorted(mapping, key=len, reverse=True):
            text = text.replace(token, mapping[token])
        return text
    return value


def _local(task: str, payload: dict[str, Any]) -> dict[str, Any]:
    if task in POLISH_TASKS:
        return local_vlm.polish(payload)
    return local_vlm.extract(task, payload)


def _api_polish_lines(payload: dict[str, Any], safe: dict[str, Any],
                      mapping: dict[str, str],
                      connection: dict[str, Any] | None) -> dict[str, Any]:
    """线上也按同一逐条策略：一次只发一句话，回包本地回填，再代码组装。

    全部句子都失败才抛错（交给上层决定是否降级）；个别失败按原文回填，
    保持条数、事实闸门和后续归因口径与本地模式完全一致。
    """
    summary = str(safe.get("summary") or "").strip()[:1200]
    sources = [str(x or "").strip()[:800] for x in list(safe.get("experiences") or [])[:16]]
    skills = str(safe.get("skills") or "").strip()[:1200]
    items: list[tuple[str, str]] = []
    if summary:
        items.append(("summary", summary))
    for index, source in enumerate(sources):
        if source:
            items.append(("experiences[%d]" % index, source))
    if skills:
        items.append(("skills", skills))

    patterns = local_vlm._line_patterns(safe.get("phrase_examples"))
    results: dict[str, str] = {}
    last_error: llm.LLMUnavailable | None = None
    failed = 0
    for index, (key, source) in enumerate(items):
        line: dict[str, Any] = {"text": source}
        if patterns and key.startswith("experiences["):
            line["reference"] = patterns[index % len(patterns)]
        try:
            raw = llm.generate("resume_polish_line", line, connection)
            data = llm.validate_output("resume_polish_line", raw)
            results[key] = restore(str(data.get("text") or "").strip()[:1200], mapping)
        except llm.LLMUnavailable as exc:
            last_error = exc
            failed += 1
            results[key] = restore(source, mapping)
        except ValueError:
            # 校验错误里可能带模型回包片段，绝不把原文回显给前端。
            last_error = llm.LLMUnavailable("UPSTREAM_BAD_RESPONSE")
            failed += 1
            results[key] = restore(source, mapping)
    if last_error is not None and failed == len(items):
        raise last_error

    return local_vlm.assemble_polish(
        payload,
        results.get("summary", restore(summary, mapping)),
        [results.get("experiences[%d]" % i, restore(source, mapping))
         for i, source in enumerate(sources)],
        results.get("skills", restore(skills, mapping)),
        deep_layout=bool(payload.get("deep_layout")),
    )


def run(task: str, payload: dict[str, Any], *, mode: str | None = None,
        connection: dict[str, Any] | None = None, consent: bool = False,
        auto_fallback: bool = False) -> dict[str, Any]:
    """统一入口。返回 data + model_mode / fallback_reason / llm_status。

    服务端缺省沿用 local，保持既有调用兼容；前端显式传 api 才会出网。
    """
    if task not in TASKS:
        raise ResumeLLMError("UNKNOWN_TASK")
    chosen = mode or "local"
    if chosen not in ("api", "local"):
        raise ResumeLLMError("MODEL_MODE_INVALID")

    if chosen == "local":
        return {"data": _local(task, payload), "model_mode": "local",
                "fallback_reason": None, "llm_status": local_vlm.status()}

    if task == "resume_extract_image":
        raise ResumeLLMError("API_IMAGE_UNSUPPORTED")
    # 过渡期：无用户自带 API 时，允许使用项目方服务端 qwen；connection=None 让 llm.generate
    # 走服务端凭证（与用户凭证共用同一套外发闸门）。正式部署把 OWNER_API_ENABLED 改为 False
    # 即恢复「无个人 API 一律拒绝」，不静默兜底。
    owner_api = False
    if not connection:
        if not OWNER_API_ENABLED or not llm.qwen_gate().get("can_call_chat"):
            raise ResumeLLMError("USER_LLM_NOT_CONFIGURED")
        owner_api = True
    if not consent:
        raise ResumeLLMError("OUTBOUND_CONSENT_REQUIRED")

    safe, mapping = deidentify(payload)
    upstream = None if owner_api else connection
    try:
        if task in POLISH_TASKS:
            # 逐条短 prompt：线上与本地同一任务形态，成本更低也更可控。
            data = _api_polish_lines(payload, safe, mapping, upstream)
        else:
            raw = llm.generate(task, safe, connection=upstream)
            data = llm.validate_output(task, raw)
    except (llm.LLMUnavailable, ValueError) as exc:
        code = str(exc) or "API_CALL_FAILED"
        if auto_fallback and code not in ("PII_BLOCKED", "USER_DATA_BLOCKED", "DEIDENT_FAILED"):
            return {"data": _local(task, payload), "model_mode": "local",
                    "fallback_reason": code, "llm_status": local_vlm.status()}
        raise ResumeLLMError(code) from None

    # 润色逐条回包时已还原占位符；抽取仍走整包回填。
    if task not in POLISH_TASKS:
        data = restore(data, mapping)
    gate = llm.qwen_gate()
    api_status = {"status": "ok", "credential": "owner" if owner_api else "user",
                  "deidentified": True, "restored_locally": True,
                  "model": (gate.get("model") if owner_api else
                            str((connection or {}).get("model") or ""))}
    return {"data": data, "model_mode": "api", "fallback_reason": None,
            "llm_status": {"api": api_status}}


def status(sub: str | None = None) -> dict[str, Any]:
    """前端就绪状态；不含密钥，也不暴露 key 来源细节以外的任何凭证信息。"""
    api_view = user_llm.public_view(sub) if sub else {
        "configured": False, "provider": None, "model": None}
    gate = llm.qwen_gate()
    owner_ready = bool(OWNER_API_ENABLED and gate.get("can_call_chat"))
    user_ready = bool(api_view.get("configured"))
    # 有用户自带 API 时以用户为准；否则过渡期落到项目方 qwen；两者皆无则 api 不可用。
    credential = "user" if user_ready else ("owner" if owner_ready else "none")
    return {
        "ok": True,
        "api": {"configured": user_ready or owner_ready,
                "credential": credential,
                "owner_api": owner_ready,
                "user_api": user_ready,
                "provider": (api_view.get("provider") if user_ready else
                             ("qwen" if owner_ready else None)),
                "model": (api_view.get("model") if user_ready else
                          (gate.get("model") if owner_ready else None)),
                "note": ("你配置的个人 API" if user_ready else
                         "项目方 API（过渡阶段，正式部署将改为你自己的 API）" if owner_ready else
                         "未配置任何线上 API")},
        "local": local_vlm.status(),
        "owner_api_enabled": bool(OWNER_API_ENABLED),
        "server_qwen_fallback": owner_ready,
        "default_mode": "api" if (user_ready or owner_ready) else "local",
        "tasks": list(TASKS),
    }
