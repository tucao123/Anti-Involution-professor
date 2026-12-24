#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""职引者 ZHIYIN · 本地多模态模型层（Ollama / Qwen3-VL-4B）

设计取舍（与 llm.py 云端通道严格分离）：
1. 端点固定为本机回环 127.0.0.1:11434，禁止指向任何远程地址——图片与简历原文不出机。
2. 因此这里**不做** llm.assert_outbound_safe 的「C 级原文禁止外发」拦截：本地推理不构成外发。
   但输出端复用同一套 fail-closed：privacy.scan_pii + job_info._PROFILING_WORDS + 字段白名单，
   模型幻觉出的姓名 / 手机 / 画像词一律整批拒绝，而不是尽力抹除。
3. 图片只在内存中转 base64，绝不落盘、不写 vault、不写 RAG、不写审计原文。
4. Ollama 未安装 / 模型未拉取 / 服务未启动时，status() 如实标注，所有方法抛 LocalVLMUnavailable，
   由调用方（server 端点）如实返回 503，不静默降级到正则，避免伪装成模型结果。
5. 模型名、端点、超时可从配置读取；固定 qwen3-vl:4b-instruct（Q4 约 3.3 GB，适配
   8 GB 显存）。必须用 Instruct 版：它支持关闭思考、输出稳定；qwen3-vl:4b（思考版）
   无关闭开关、易吃光输出预算导致解析失败，已从本机删除，不要配置回去。

双接口（LOCAL_VLM_API_STYLE 切换，默认 ollama）：
  - ollama（原生 qwen）：POST {root}/api/chat，think:false + /no_think + format:json。
    Qwen3  thinking 开关在原生端点才可靠，长文本也不会把预算全烧在思考上。
  - openai（兼容）：POST {root}/v1/chat/completions，response_format=json_object + chat_template_kwargs。
两条路径共用同一套 prompt / 结构化校验 / PII fail-closed，单次请求、失败如实报错，不做多请求重试。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, ValidationError, field_validator

import layout_plan  # 编排契约：代码侧组装 layout_plan_v1，不让模型写长 JSON
import llm  # 复用结构化输出契约，避免重复造轮子
import job_info    # fail-closed：画像词闸门（coerce_profile 输出校验）
import privacy     # fail-closed：PII 扫描（coerce_profile 输出校验）
import skill_text  # 技能闸门：占位符清洗（解析 / 润色两处共用）
import user_jd     # 技能词典：粗粒度类别 + 具体技术栈原词归类
from secure_config import cfg, note_qwen_call

DEFAULT_BASE = "http://127.0.0.1:11434"          # 原生根地址（无 /v1）
# 固定用 Instruct 版：它支持关闭思考；qwen3-vl:4b（思考版）无关闭开关，思考会吃光
# 输出预算导致解析失败，已从本机删除，切勿把 LOCAL_VLM_MODEL 配回思考版。
DEFAULT_MODEL = "qwen3-vl:4b-instruct"
# 上下文规格必须与业务请求一致，否则 Ollama 会因规格变化重新加载整模型。
NUM_CTX = 16384
# Ollama 默认模型目录；可通过 OLLAMA_MODELS 环境变量覆盖，status() 会如实返回实际探测到的路径
DEFAULT_MODEL_DIR = Path.home() / ".ollama" / "models"


class LocalVLMUnavailable(Exception):
    """本地模型不可用；调用方应降级，不向用户回显细节。"""


def base_url() -> str:
    """原生根地址（无 /v1 后缀），两条接口都从这里派生。"""
    return (cfg.get("LOCAL_VLM_BASE_URL", DEFAULT_BASE).rstrip("/") or DEFAULT_BASE).removesuffix("/v1")


def api_style() -> str:
    """接口风格：ollama（原生 /api/chat，默认）或 openai（/v1/chat/completions）。"""
    v = cfg.get("LOCAL_VLM_API_STYLE", "ollama").strip().lower()
    return v if v in ("ollama", "openai") else "ollama"


def openai_url() -> str:
    return base_url() + "/v1"


def model_name() -> str:
    return cfg.get("LOCAL_VLM_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def timeout_s() -> int:
    try:
        return max(5, min(600, int(cfg.get("LOCAL_VLM_TIMEOUT", "240"))))
    except ValueError:
        return 240


def token_budget() -> int:
    """长经历解析 / 逐条润色需要更大输出预算；仍留上限防止单个请求拖垮本机。"""
    try:
        return max(512, min(12288, int(cfg.get("LOCAL_VLM_MAX_TOKENS", "6144"))))
    except ValueError:
        return 6144


def _host_ok(url: str) -> bool:
    """硬约束：只允许本机回环端点，杜绝把简历图片发往远程。兼容带 /v1 的旧配置。"""
    u = url.lower().removesuffix("/v1")
    return bool(re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", u))


def model_dir() -> dict[str, Any]:
    """返回本机模型权重目录的探测结果（路径只用于告知用户，不含任何密钥）。
    优先取 OLLAMA_MODELS 环境变量，其次取配置 LOCAL_VLM_MODELS_DIR，最后才是默认目录。"""
    import os

    env = (os.environ.get("OLLAMA_MODELS") or "").strip()
    configured = cfg.get("LOCAL_VLM_MODELS_DIR", "").strip()
    if env:
        path, source = Path(env).expanduser(), "OLLAMA_MODELS 环境变量"
    elif configured:
        path, source = Path(configured).expanduser(), "LOCAL_VLM_MODELS_DIR 配置"
    else:
        path, source = DEFAULT_MODEL_DIR, "Ollama 默认目录"
    manifests = path / "manifests"
    blobs = path / "blobs"
    found = manifests.is_dir() or blobs.is_dir()
    return {
        "path": str(path),
        "source": source,
        "exists": path.is_dir(),
        "has_manifests": manifests.is_dir(),
        "has_blobs": blobs.is_dir(),
        "model_found": found,
    }


def _ollama_raw_tags() -> dict[str, Any] | None:
    """直连 Ollama 原生 /api/tags（比 OpenAI 兼容端点更适合探测与列模型）。"""
    base = base_url()
    if not _host_ok(base):
        return None
    root = base[:-3] if base.endswith("/v1") else base  # /v1 -> /
    req = urllib.request.Request(root + "/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def _ollama_resident() -> dict[str, Any] | None:
    """读取 Ollama /api/ps：只看哪些模型已在显存，不返回任何用户文本。"""
    base = base_url()
    if not _host_ok(base):
        return None
    root = base[:-3] if base.endswith("/v1") else base
    req = urllib.request.Request(root + "/api/ps", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def keep_alive() -> str:
    """Ollama 驻留时长；默认 30m，避免润色完几分钟后又变成 60s 冷启动。"""
    value = (cfg.get("LOCAL_VLM_KEEP_ALIVE", "30m") or "").strip()
    return value or "30m"


_PREWARM: dict[str, Any] = {"state": "idle", "seconds": None, "at": None, "error": ""}


def _set_prewarm(state: str, seconds: float | None = None, error: str = "") -> dict[str, Any]:
    _PREWARM.update({"state": state, "seconds": seconds, "at": time.time(), "error": error})
    return dict(_PREWARM)


def prewarm(force: bool = False) -> dict[str, Any]:
    """把权重提前装进显存，把冷加载耗时从「用户首次润色」移到服务启动阶段。

    只发一个不含用户数据的 ping，不经过业务 prompt / schema；成功即标记 ready。
    已驻留时直接返回，重复调用不会重复加载。OpenAI 兼容风格没有可靠的驻留探测，
    如实标 disabled，由真实 SLO 用例按首次调用耗时硬断言。
    """
    if api_style() != "ollama":
        return _set_prewarm("disabled", error="OPENAI_STYLE_NO_PS_API")
    if not _host_ok(base_url()):
        return _set_prewarm("failed", error="ENDPOINT_NOT_LOOPBACK")
    if not force:
        ps = _ollama_resident() or {}
        if any(str(m.get("name") or m.get("model") or "") == model_name()
               for m in (ps.get("models") or []) if isinstance(m, dict)):
            return _set_prewarm("ready", seconds=0, error="already_resident")
    body = {
        "model": model_name(),
        "messages": [{"role": "user", "content": "ping"}],
        "stream": False,
        "think": False,
        "keep_alive": keep_alive(),
        # num_ctx 必须和业务请求一致，否则 Ollama 会因上下文规格变化再次整模型重载：
        # 实测 ping 用默认 2048 预热后，首次润色（16384）仍要再花 55s。
        "options": {"temperature": 0.1, "num_predict": 1, "num_ctx": NUM_CTX},
    }
    started = time.perf_counter()
    try:
        req = urllib.request.Request(
            base_url() + "/api/chat", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout_s()) as resp:
            resp.read(2048)
        return _set_prewarm("ready", round(time.perf_counter() - started, 2))
    except urllib.error.HTTPError as exc:
        return _set_prewarm("failed", round(time.perf_counter() - started, 2),
                            "MODEL_HTTP_%d" % exc.code)
    except TimeoutError:
        return _set_prewarm("failed", round(time.perf_counter() - started, 2), "TIMEOUT")
    except Exception:
        return _set_prewarm("failed", round(time.perf_counter() - started, 2), "UNREACHABLE")


def status() -> dict[str, Any]:
    """供 /api/local-vlm/status 使用；不含任何图像或文本内容。"""
    base = base_url()
    name = model_name()
    tags = _ollama_raw_tags()
    names: list[str] = []
    if tags and isinstance(tags.get("models"), list):
        names = [str(m.get("name") or "") for m in tags["models"] if isinstance(m, dict)]
    exact = any(n == name or n.startswith(name + ":") for n in names)
    # 模型 tag 可能带后缀（如 latest / q4_K_M）；按系列名兜底匹配，避免误判未拉取
    family = name.split(":")[0]
    family_hit = any(n.split(":")[0] == family for n in names)
    md = model_dir()
    style = api_style()
    endpoint = base + ("/api/chat" if style == "ollama" else "/v1/chat/completions")
    return {
        "ok": True,
        "provider": "ollama-local",
        "api_style": style,
        "endpoint": endpoint,
        "endpoint_loopback_only": _host_ok(base),
        "model": name,
        "server_reachable": tags is not None,
        "model_pulled": exact or family_hit,
        "models_on_server": names[:20],
        "model_dir": md,
        "keep_alive": keep_alive(),
        "prewarm": dict(_PREWARM),
        "data_leaves_device": False,
        "ready": bool(tags is not None and (exact or family_hit)),
        "reason": (
            "Ollama 服务不可达（未启动或未安装）" if tags is None else
            ("模型未拉取，请先执行 ollama pull " + name if not (exact or family_hit) else "本地视觉模型就绪")
        ),
    }


# ---------------------------------------------------------------------------
# 简历抽取契约：字段结构与 job_info.to_coarse_job_profile 对齐，但只由模型做语义识别，
# 公司名 / 学校名 / 个人信息 / 画像字段一律禁止输出，输出后仍过 fail-closed。
# ---------------------------------------------------------------------------
StrictModel = llm.StrictModel  # 单一契约来源

ShortField = Annotated[str, Field(max_length=80)]
CertList = Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=20)]
# 项目/实习经历要能支撑逐条润色与导出：保留原文完整的技术栈、动作与结果，
# 只留 120 字会把真实项目压成一句空话，导致「润色后反而比原文少」。
ExpList = Annotated[list[Annotated[str, Field(max_length=1200)]], Field(max_length=20)]


def _as_list(v: Any, *, limit: int = 60, count: int = 20) -> list[str]:
    """模型偶尔把数组字段输出成中文顿号/逗号分隔的字符串，归一为列表（减法：适配而非较劲）。
    limit/count 可调：项目经历用更宽上限，证书/技能等短词保持默认。"""
    if isinstance(v, list):
        return [str(x)[:limit] for x in v if isinstance(x, (str, int, float))][:count]
    if isinstance(v, str) and v.strip():
        parts = re.split(r"[、,，;；\n]+", v)
        return [p.strip()[:limit] for p in parts if p.strip()][:count]
    return []


class ResumeExtract(StrictModel):
    # 身份 / 概述字段只用于本机回填「简历润色」输入框，coerce_profile 不会把它们
    # 放进画像（job_profile），因此不进 RAG / 专家 / 向量库，也不落盘。
    name: ShortField = Field(default="", description="姓名，仅本机回填简历输入框")
    contact: Annotated[str, Field(max_length=160)] = Field(default="", description="电话 / 邮箱原文，仅本机回填")
    phone: Annotated[str, Field(max_length=40)] = Field(default="", description="手机号原文，仅本机回填")
    email: Annotated[str, Field(max_length=80)] = Field(default="", description="邮箱原文，仅本机回填")
    school: ShortField = Field(default="", description="毕业院校原文，仅本机回填")
    age: ShortField = Field(default="", description="年龄原文，仅本机回填")
    politics: ShortField = Field(default="", description="政治面貌原文，仅本机回填")
    summary: Annotated[str, Field(max_length=1200)] = Field(default="", description="原文个人简介 / 自我评价")
    target_role: ShortField = Field(default="", description="求职意向 / 目标岗位，无则空串")
    salary_expectation: ShortField = Field(default="", description="期望薪资，如 7000-9000元/月；无则空串")
    major: ShortField = Field(default="", description="专业")
    education: ShortField = Field(default="", description="学历层次，如本科 / 硕士")
    education_detail: Annotated[str, Field(max_length=1200)] = Field(
        default="", description="教育经历原文串：学校 / 专业 / 起止时间 / 排名 / 主修课程，照原文保留")
    certificates: CertList = Field(default_factory=list, description="证书名称，不含发证机构")
    honors: CertList = Field(default_factory=list, description="荣誉奖项短名")
    skills: CertList = Field(default_factory=list, description="技能关键词短名，不含句子")
    # 两个章节互不重复：工作经历放任职 / 实习 / 校园职务，项目经历放具体项目。
    # 单位名保留原文真名（用户需要真名；隐私边界是不落盘 / 不外发 / no-store）。
    experience_context: ExpList = Field(default_factory=list, description="工作 / 实习 / 校园职务经历：每项含真实单位名 + 岗位或职务 + 做了什么 + 结果；不要写具体项目，项目放 project_context")
    project_context: ExpList = Field(default_factory=list, description="项目经历：每项含项目名 + 技术栈 + 做了什么 + 结果；不要与工作经历重复")
    level_hint: Annotated[str, Field(pattern=r"^(junior|senior|unspecified)$")] = Field(
        default="unspecified", description="仅据岗位语境判断的级别")

    _norm = field_validator("certificates", "honors", "skills", mode="before")(
        lambda cls, v: _as_list(v))
    _norm_exp = field_validator("experience_context", "project_context", mode="before")(
        lambda cls, v: _as_list(v, limit=1200, count=20))


class PolishLine(StrictModel):
    """逐条短 prompt 的唯一输出契约：一句话改写结果。"""
    text: Annotated[str, Field(max_length=1200)] = Field(default="", description="一句话改写结果")


# 逐条短 prompt：一次调用只改一句话。长规则、JSON 结构、layout_plan 与诊断
# 全部由代码侧组装；模型只做它擅长的事——把一句话换个更清楚的说法。
POLISH_LINE_INSTRUCTION = (
    '把这句话改写成更清楚的简历表达；保留原文的事实、数字、专有名词和动作结果，不新增内容。'
    '只输出 JSON：{"text":"改写结果"}'
)


RESUME_EXTRACT_SYSTEM = """简历字段抽取器。只输出一个JSON对象，字段名用英文，不要思考过程、不要markdown、不要解释。
身份字段仅限九个：name 填姓名原文，contact 填电话与邮箱原文（多个用「 / 」分隔，不要只留一个），phone 只填手机号原文，email 只填邮箱原文，school 填毕业院校原文，age 填年龄原文，politics 填政治面貌原文，summary 填「个人简介 / 自我评价 / 自我介绍」整段原文，education_detail 填教育经历整段原文（学校、专业、起止时间、排名、主修课程都保留，不要概括成学历二字）。没有就空串，不要编造、不要改写。这九个字段只用于把简历填回输入框，不会被用作岗位画像。
单位名一律照抄原文真名（如「洛阳理工学院」「某某科技有限公司」），不要写「某学校」「某单位」——用户导出简历需要真实单位名；全链路只在本机内存处理，不落盘不外发。
除以上九个身份字段外的其它字段禁止夹带：证件号、住址、性别。
禁止输出评分/画像词。skills 只写技能关键词。没有的字段留空字符串或空数组。
salary_expectation 填简历里的期望薪资原文（如「7000-9000元/月」），没有就留空串，不要估算。
education 只填学历层次（本科/硕士/博士/大专），若写成「计算机科学与技术（本科）」要拆出「本科」；不要把学校名当学历。
experience_context 只写工作 / 实习 / 校园职务：真实单位名 + 岗位或职务 + 做了什么 + 结果（如「某某学院：学习委员，搭建师生沟通渠道，组织班级学风建设」）；没有任职经历就空数组。不要把项目写进来。
project_context 只写具体项目：项目名 + 技术栈 + 做了什么 + 结果（如「RAG答疑机器人：Python+LlamaIndex+重排，做文档入库与引用问答，支持多轮追问」）；没有项目就空数组。
两个字段互不重复：同一段内容只能出现在其中一个字段。每项最多1200字，各最多20项。逐项照原文完整保留技术名词、动作与结果，不要合并、不要概括成极短短句、不要删掉结果描述。
level_hint 只能填 junior / senior / unspecified 三者之一（初级/应届填 junior，资深/高级填 senior，其余或不确定填 unspecified），不要填中文或其他值。"""


def _build_messages(task: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    # 只给紧凑字段名清单（不塞完整 JSON Schema：既省 token，也避免视觉模型照着中文简历结构乱命名字段）
    fields = ("name, contact, phone, email, school, age, politics, summary, education_detail, "
              "target_role, salary_expectation, major, education, certificates, honors, skills, "
              "experience_context, project_context, level_hint")
    split_hint = ("\n任职 / 实习 / 校园职务放 experience_context，具体项目放 project_context；"
                  "同一内容不得同时出现在两个字段：这是简历里「工作经历」和「项目经历」两个章节，不能重复。"
                  "\n单位名照抄原文真名，不要写「某单位 / 某学校」。")
    if task == "resume_extract_image":
        # 图片视觉识别时模型容易把多个项目合并成一条；明确逐条列出，向文本路径看齐。
        text = ("从这张简历图片逐字识别并抽取岗位字段。只输出JSON对象，字段名用英文：" + fields +
                split_hint +
                "\n逐条阅读图片里的每段任职和每个项目，一项一条、不要合并，各最多20项；"
                "每项最多1200字，必须照图片原文保留技术名词、动作与结果，不要缩成短句；"
                "education/薪资/技能/证书都要按图片原文抽，图片里没有的才留空。")
    else:
        text = ("从这段简历文字抽取岗位字段。只输出JSON对象，字段名用英文：" + fields +
                split_hint +
                "\n每项经历照原文完整保留技术名词、动作与结果，最多20项、每项最多1200字，不要合并或概括。" +
                "\n\n简历文字：\n" + str(payload.get("resume_text") or "")[:12000])
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]

    image_b64 = payload.get("image_base64")
    if task == "resume_extract_image":
        if not image_b64 or not isinstance(image_b64, str):
            raise LocalVLMUnavailable("IMAGE_MISSING")
        mime = str(payload.get("image_mime") or "image/jpeg")
        if mime not in ("image/jpeg", "image/png", "image/webp", "image/bmp"):
            raise LocalVLMUnavailable("IMAGE_MIME_UNSUPPORTED")
        content.append({"type": "image_url",
                        "image_url": {"url": "data:%s;base64,%s" % (mime, image_b64)}})
    return [
        {"role": "system", "content": RESUME_EXTRACT_SYSTEM},
        {"role": "user", "content": content if len(content) > 1 else text},
    ]


_EXAMPLE_LINE_RE = re.compile(r"^\s*\d+\.\s*\[[^\]]+\]\s*(.+)$")
_SLOT_RE = re.compile(r"〔[^〕]{1,12}〕")


def _line_patterns(examples: Any) -> list[str]:
    """从召回卡示范段里只取骨架句子（不取说明/规则），每条短 prompt 最多带一条。"""
    out: list[str] = []
    for line in str(examples or "").splitlines():
        match = _EXAMPLE_LINE_RE.match(line)
        if match:
            pattern = match.group(1).strip()[:120]
            if pattern and pattern not in out:
                out.append(pattern)
    return out[:8]


def _build_line_messages(source: str, pattern: str = "") -> list[dict[str, Any]]:
    """一次调用只给一句话 + 极简指令；可选一条骨架句式，不塞整份 JSON 契约。"""
    text = "原文：" + str(source or "").strip()[:1200]
    if pattern:
        text += "\n参考句式：" + str(pattern).strip()[:120]
    return [{"role": "system", "content": POLISH_LINE_INSTRUCTION},
            {"role": "user", "content": text}]


def _rewrite_line(source: str, pattern: str = "") -> str:
    """单句改写；调用失败原样抛出，由上层决定整批降级还是逐条回退。"""
    data = _invoke_model(_build_line_messages(source, pattern), PolishLine)
    return str(data.get("text") or "").strip()[:1200]


def build_layout_plan(polished: dict[str, Any]) -> dict[str, Any]:
    """代码按已对齐的润色结果生成 layout_plan_v1，schema / 闸门 / 归因都不用改。"""
    def item(text: str, ref: str) -> dict[str, Any]:
        return {"text": str(text or "").strip()[:1200], "source_ref": ref, "used_cards": []}

    sections: list[dict[str, Any]] = []
    summary = str(polished.get("summary") or "").strip()
    if summary:
        sections.append({"key": "summary", "mode": "paragraph",
                         "items": [item(summary, "summary")]})
    experiences = [str(x or "").strip() for x in (polished.get("experiences") or [])]
    if experiences:
        sections.append({"key": "experiences", "mode": "bullets",
                         "items": [item(text, "experiences[%d]" % i)
                                   for i, text in enumerate(experiences[:20]) if text]})
    skills = str(polished.get("skills") or "").strip()
    if skills:
        sections.append({"key": "skills", "mode": "paragraph",
                         "items": [item(skills, "skills")]})
    return {"version": layout_plan.VERSION, "sections": sections}


def assemble_polish(payload: dict[str, Any], summary: str, experiences: list[str],
                    skills: str, *, deep_layout: bool = True) -> dict[str, Any]:
    """把逐条结果装回原 schema，复用同一套对齐 / 诊断 / 编排闸门。"""
    data = {
        "polished": {"summary": str(summary or "").strip()[:1200],
                     "experiences": [str(x or "").strip()[:1200]
                                     for x in list(experiences or [])[:20]],
                     "skills": str(skills or "").strip()[:1200]},
        "diagnostics": [],
        "note": "未改动你的事实与时间；只调整表达。",
        "layout_plan": {"version": layout_plan.VERSION, "sections": []},
    }
    aligned = _align_polish(data, payload)
    # 先过事实闸门再生成编排：计划里的 text 必须与最终导出的 polished 完全一致。
    if deep_layout:
        aligned["layout_plan"] = build_layout_plan(aligned["polished"])
    return aligned


# 视觉模型常照着简历输出中文字段名 / 嵌套对象；统一归一到英文契约键。
_KEY_ALIAS = {
    "期望岗位": "target_role", "目标岗位": "target_role", "求职意向": "target_role",
    "专业": "major", "学历": "education",
    "证书": "certificates", "荣誉": "honors", "奖项": "honors",
    "技能": "skills", "专业技能": "skills", "技能方向": "skills",
    "项目经历": "experience_context", "实习经历": "experience_context", "经历": "experience_context",
    "级别": "level_hint",
}


def _normalize_keys(obj: dict[str, Any]) -> dict[str, Any]:
    """把模型输出的中文字段名 / 嵌套「教育背景」归一成英文契约键（减法：一次归一，契约不变）。"""
    out: dict[str, Any] = {}
    for k, v in obj.items():
        key = _KEY_ALIAS.get(str(k).strip(), str(k).strip())
        if k == "教育背景" and isinstance(v, dict):
            for kk, vv in v.items():
                merged = _KEY_ALIAS.get(str(kk).strip(), "")
                if "专业" in str(kk):
                    out["major"] = vv
                elif "学历" in str(kk):
                    out["education"] = vv
                elif merged:
                    out[merged] = vv
            continue
        if "专业" in str(k) and "学历" in str(v):  # 形如 {"专业/学历":"统计学·本科"}
            parts = re.split(r"[·/、]", str(v))
            out["major"] = parts[0].strip()
            if len(parts) > 1:
                out["education"] = parts[1].strip()
            continue
        out[key] = v
    # 薪资属用户自填的岗位约束字段（非画像/非预测），保留模型抽取结果。
    # 中文键归一到契约键；只保留简短薪资串，避免带出无关句子。
    if "期望薪资" in out:
        out["salary_expectation"] = out.pop("期望薪资")
    sal = str(out.get("salary_expectation") or "").strip()
    if sal:
        m = re.search(r"(\d[\d,\.]*\s*[-~—至到]\s*\d[\d,\.]*\s*(?:元|k|K|万)?(?:/月|每月|/月)?|\d[\d,\.]*\s*(?:元|k|K|万)\s*(?:以上|以下|起)?)", sal)
        out["salary_expectation"] = (m.group(1).strip() if m else sal[:30])
    # level_hint 归一到契约枚举（junior/senior/unspecified）。模型常输出中文级别词
    # 或空串，直接交给 Pydantic 会校验失败；这里先把弱信号字段归一，避免整批拒绝。
    _lh = str(out.get("level_hint") or "").strip().lower()
    if _lh in ("junior", "senior", "unspecified"):
        out["level_hint"] = _lh
    elif re.search(r"高级|资深|senior|专家|架构师|十年|8年|5年以上", _lh):
        out["level_hint"] = "senior"
    elif re.search(r"初级|应届|实习|junior|入门|1年|两年", _lh):
        out["level_hint"] = "junior"
    else:
        out["level_hint"] = "unspecified"
    # 字段串位纠正：major 里混进学历（如「统计学·本科」）时拆出学历补 education；
    # education 被填成「某学校 / 某单位」等非学历词时忽略。
    major = str(out.get("major") or "")
    if re.search(r"博士|硕士|研究生|本科|大专|专科|学士", major):
        m = re.search(r"(博士|硕士|研究生|本科|大专|专科|学士)", major)
        if m and not re.search(r"博士|硕士|研究生|本科|大专|专科|学士", str(out.get("education") or "")):
            out["education"] = m.group(1)
        out["major"] = re.sub(r"[·/（(].*$", "", major).strip() or major
    # 学历归一：模型常输出英文（bachelor/master）或噪声（某学校），统一到中文学历层次，
    # 避免前端学历字段显示英文/空值。顺序：英文学位 → 中文关键词 → 噪声清空。
    _edu = str(out.get("education") or "").strip()
    _edu_l = _edu.lower()
    _edu_map = [
        (r"博士|ph\.?d|doctor", "博士"),
        (r"硕士|master|研究生|m\.?s\.?c", "硕士"),
        (r"本科|bachelor|学士|undergraduate|^本科$", "本科"),
        (r"大专|专科|college|associate|职业技术学院", "大专"),
        (r"高中|中专|secondary", "高中"),
    ]
    _edu_hit = ""
    for _pat, _cn in _edu_map:
        if re.search(_pat, _edu_l) or re.search(_pat, _edu):
            _edu_hit = _cn
            break
    if _edu_hit:
        out["education"] = _edu_hit
    elif re.search(r"某学校|某单位|大学|学院|某大学", _edu) or not _edu:
        # 噪声或空：尝试从专业字段补学历，补不到就留空（由前端手写）
        if not re.search(r"博士|硕士|本科|大专|专科|研究生|学士", str(out.get("major") or "")):
            out["education"] = ""
    else:
        out["education"] = _edu[:40]
    # 字符串字段硬截断到契约上限 80，避免偶发超长整批校验失败（弱信号字段，截断无害）
    for _k in ("target_role", "major", "education"):
        if _k in out:
            out[_k] = str(out[_k])[:80] if out[_k] is not None else ""
    return out


def _build_request(style: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """按接口风格构造请求体。两条路径都关思考、都要 JSON，参数用各自端点认的写法。"""
    budget = token_budget()
    if style == "ollama":
        # 原生 /api/chat：think:false 是原生参数；/no_think 是 Qwen3 官方硬开关；
        # format:json 约束结构化输出；num_predict 给足预算避免思考吃光后 content 空。
        native = []
        for m in messages:
            item = {"role": m.get("role"), "content": ""}
            c = m.get("content")
            images: list[str] = []
            if isinstance(c, str):
                item["content"] = c
            elif isinstance(c, list):
                for part in c:
                    if part.get("type") == "text":
                        item["content"] += str(part.get("text") or "")
                    elif part.get("type") == "image_url":
                        url = str((part.get("image_url") or {}).get("url") or "")
                        if url.startswith("data:") and "," in url:
                            images.append(url.split(",", 1)[1])
            if images:
                item["images"] = images
            native.append(item)
        if native and native[0].get("role") == "system":
            native[0]["content"] = "/no_think\n" + str(native[0].get("content") or "")
        return {
            "model": model_name(),
            "messages": native,
            "stream": False,
            "think": False,
            "format": "json",
            "keep_alive": keep_alive(),
            # 默认 4096 上下文装不下大图的视觉 token（4407 就会直接 400）。
            # 前端已把图片降到最长边 1600px，这里再显式给足上下文余量。
            # 长经历逐条解析 / 润色需要更大的上下文，8192 装不下 16 条长经历 + 输出。
            "options": {"temperature": 0.1, "num_predict": budget, "num_ctx": NUM_CTX},
        }
    # OpenAI 兼容 /v1/chat/completions：image_url data URL + response_format + chat_template_kwargs
    return {
        "model": model_name(),
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": budget,
        "stream": False,
        "think": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_object"},
    }


def _repair_truncated_json(text: str) -> dict[str, Any] | None:
    """抢救被 num_predict 截断的半截 JSON：从首个 { 起扫描括号/引号，遇到不配对
    或字符串悬空即在此收尾，补全缺失的引号与闭合符再解析。仅在 strip_json 失败后
    调用，属于 fail-safe；能解析完整 JSON 时不会走到这里。"""
    start = text.find("{")
    if start < 0:
        return None
    s = text[start:]
    in_str = False
    esc = False
    stack: list[str] = []
    cutoff = len(s)
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            want = "{" if ch == "}" else "["
            if stack and stack[-1] == want:
                stack.pop()
            else:  # 遇到不配对的闭合符，说明后面是垃圾/解释文字，截断于此
                cutoff = i
                break
    s = s[:cutoff]
    if in_str:
        s += '"'  # 收尾：字符串没闭合
    # 截断可能停在逗号/冒号中间，去掉悬空分隔符
    s = s.rstrip()
    while s and s[-1] in ",:":
        s = s[:-1].rstrip()
    closes = "".join("}" if c == "{" else "]" for c in reversed(stack))
    try:
        obj = json.loads(s + closes)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError):
        return None


def _parse_json_candidates(style: str, result: dict[str, Any]) -> dict[str, Any] | None:
    """候选逐个试：先标准解析，再对损坏文本做配平修复，任一成功即返回。"""
    for candidate in _content_candidates(style, result):
        parsed = llm.strip_json(candidate)
        if parsed is not None:
            return parsed
        repaired = _repair_truncated_json(candidate)
        if repaired is not None:
            return repaired
    return None


def _content_candidates(style: str, result: dict[str, Any]) -> list[str]:
    """按优先级返回待解析文本候选， extract() 逐个试到能解析 JSON 为止。

    qwen3-vl 的 thinking 变体即使在 think:false 下也会生成思考。思考吃预算时
    content 常见三种坏形态：整段为空、半截 JSON（有 { 无 }）、夹带解释文字；
    原文捞不到时再从 thinking 里捞一次。这里只负责给候选，能否解析由 strip_json 判定，
    不在本函数里提前 strip，避免「content 非空但已损坏」被误判为无需兜底。"""
    try:
        if style == "ollama":
            msg = result["message"]
            candidates: list[str] = []
            content = str(msg.get("content") or "")
            if content.strip():
                candidates.append(content)
            think = str(msg.get("thinking") or "")
            if think and "{" in think:
                candidates.append(think)
            return candidates or [""]
        return [str(result["choices"][0]["message"]["content"])]
    except (KeyError, IndexError, TypeError):
        raise LocalVLMUnavailable("BAD_RESPONSE") from None


def _invoke_model(messages: list[dict[str, Any]], schema: type[StrictModel]) -> dict[str, Any]:
    """本机模型统一调用：端点锁回环 + schema fail-closed + 错误码归类。"""
    base = base_url()
    if not _host_ok(base):
        raise LocalVLMUnavailable("ENDPOINT_NOT_LOOPBACK")
    style = api_style()
    url = base + "/api/chat" if style == "ollama" else base + "/v1/chat/completions"
    body = _build_request(style, messages)

    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s()) as resp:
            result = json.loads(resp.read().decode("utf-8", errors="ignore"))
        parsed = _parse_json_candidates(style, result)
        if parsed is None:
            raise LocalVLMUnavailable("NOT_JSON")
        data = schema.model_validate(_normalize_keys(parsed)).model_dump()
        note_qwen_call(True)
        return data
    except ValidationError:
        note_qwen_call(False)
        raise LocalVLMUnavailable("SCHEMA_VALIDATION_FAILED") from None
    except LocalVLMUnavailable:
        note_qwen_call(False)
        raise
    except urllib.error.HTTPError as exc:
        # HTTPError 是 URLError 子类，若不先捕获会被误报成「Ollama 未启动」。
        # 典型真实原因：大图视觉 token 超过 Ollama 默认 4096 上下文（detail 含 context size）。
        note_qwen_call(False)
        try:
            detail = exc.read().decode("utf-8", errors="ignore")[:300]
        except Exception:
            detail = ""
        if "context size" in detail or "exceeds the available context" in detail:
            raise LocalVLMUnavailable("CONTEXT_TOO_LONG") from None
        raise LocalVLMUnavailable("MODEL_HTTP_%d" % exc.code) from None
    except (urllib.error.URLError, ConnectionResetError, BrokenPipeError):
        note_qwen_call(False)
        raise LocalVLMUnavailable("UNREACHABLE") from None
    # 超时不是 URLError 子类：单独归类，避免掉进笼统的 LOCAL_VLM_ERROR
    except TimeoutError:
        note_qwen_call(False)
        raise LocalVLMUnavailable("TIMEOUT") from None
    except Exception as exc:
        note_qwen_call(False)
        # 保留真实异常类型到 stderr，避免兜底码让问题无法诊断
        import sys
        print("[local_vlm] LOCAL_VLM_ERROR %s: %s" %
              (type(exc).__name__, str(exc)[:200]), file=sys.stderr, flush=True)
        raise LocalVLMUnavailable("LOCAL_VLM_ERROR") from None


def extract(task: str, payload: dict[str, Any]) -> dict[str, Any]:
    """调用本机 VLM 抽取岗位字段；返回已过 Schema 校验的 dict。失败抛 LocalVLMUnavailable。"""
    if task not in ("resume_extract_image", "resume_extract_text"):
        raise LocalVLMUnavailable("UNKNOWN_TASK")
    try:
        json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        raise LocalVLMUnavailable("PAYLOAD_NOT_SERIALIZABLE") from None
    return _invoke_model(_build_messages(task, payload), ResumeExtract)


# 通用技术词不算「事实」：模型把 API 改写成「接口」不应触发回退 / 闸门。
FACT_COMMON = frozenset({
    "api", "web", "html", "css", "mysql", "express", "github", "actions",
    "restful", "bi", "sql", "javascript", "python", "java", "go", "linux",
})
_FACT_RE = re.compile(r"\d+(?:\.\d+)?|[A-Za-z][A-Za-z0-9+#.]*|[“「『《][^”」』》]{1,40}[”」』》]")

# 纯中文经历（行政 / 文科）几乎没有数字或英文令牌，动作与结果被删掉时旧闸门
# 会误判为「事实齐全」。这里把中文动作 / 结果词按同义组归一化成令牌：
# 同义改写（负责→主导）不算丢事实，整类动作被删掉才算。
_CN_FACT_GROUPS = (
    ("act:own", "负责|主导|承担|参与|协助|主办"),
    ("act:build", "开发|搭建|构建|设计|编写|实现|制作"),
    ("act:opt", "优化|重构|改进|升级|迁移|精简"),
    ("act:test", "测试|联调|调试|验证|回归|排查"),
    ("act:deploy", "部署|上线|发布|交付|验收|落地"),
    ("act:analyze", "分析|梳理|调研|评估|统计|汇总|复盘"),
    ("act:ops", "维护|监控|解决|处理|保障|支撑|运营"),
    ("act:coord", "协调|推动|组织|管理|沟通|配合|培训"),
    ("res:change", "提升|提高|增加|增长|降低|减少|节约|缩短"),
    ("res:guard", "防止|避免|防范|杜绝|确保"),
)
_CN_FACT_RE = re.compile(
    "|".join("(?P<g%d>%s)" % (i, pattern)
             for i, (_label, pattern) in enumerate(_CN_FACT_GROUPS)))
_CN_FACT_LABELS = [label for label, _ in _CN_FACT_GROUPS]
_RES_LABELS = frozenset(label for label in _CN_FACT_LABELS if label.startswith("res:"))
_ACT_LABELS = frozenset(label for label in _CN_FACT_LABELS if label.startswith("act:"))

# 中文身份 / 范围限定词：语义对立组，同义改写归一到同一标签，跨组才算失真。
# 这组不进 act/res，单独用 soft=True 纳入真实性判定——只挡「限定词被换掉」，
# 不挡「负责→主导」这类同义动作改写（那是话术生效的正常表达）。
# 难点：职务名是开放词表，用「修饰＋职务后缀」模式提取；同职务的同义说法
# （学习委员/学委）归一到同一 id，避免同义改写被误判。
_IDENTITY_SUFFIX = (
    "委员|学委|文委|部长|副部长|主席|副主席|队长|副队长|班长|副班长|团支书|书记|副书记|"
    "干事|组长|会长|理事长|社长|总监|经理|主管|负责人|联系人|主持人|"
    "队员|成员|志愿者|实习生|助理|学徒|代表"
)
_IDENTITY_RE = re.compile(r"([\u4e00-\u9fa5]{1,6}?(?:%s))" % _IDENTITY_SUFFIX)
_IDENTITY_LEAD = ("担任", "作为", "曾任", "现任", "兼任", "班级", "院", "校", "系", "学生会")
_IDENTITY_ALIAS = {
    "学习委员": "学委", "学委": "学委",
    "文艺委员": "文艺委员", "文娱委员": "文艺委员",
    "学生会主席": "学生会主席", "主席": "学生会主席",
    "副总经理": "经理", "总经理": "经理", "经理": "经理",
}


def _normalize_identity(raw: str) -> str:
    """剥掉「担任 / 班级 / 学生会」等前缀，再把同义职务归一到同一 id。"""
    value = str(raw or "")
    changed = True
    while changed and value:
        changed = False
        for lead in _IDENTITY_LEAD:
            if value.startswith(lead) and len(value) > len(lead):
                value = value[len(lead):]
                changed = True
                break
    return _IDENTITY_ALIAS.get(value, value)
_SCOPE_GROUPS = (
    ("all", "全部|所有|均|皆|都|全量|每一项|各项|整个|全程|全员"),
    ("part", "部分|一些|若干|个别|少部分|一部分|某些|有的"),
    ("solo", "独立|独自|自主|单独|一人"),
    ("joint", "参与|协助|配合|协同|共同|合作|联合|组队"),
    ("active", "主导|牵头|主办|统筹|负责|承担"),
)
_SCOPE_RE = re.compile(
    "|".join("(?P<g%d>%s)" % (i, pattern)
             for i, (_label, pattern) in enumerate(_SCOPE_GROUPS)))
_SCOPE_LABELS = [label for label, _ in _SCOPE_GROUPS]


def _identity_token(text: str) -> set[str]:
    """职务/身份词归一：学习委员与学委视为同一身份，换职务才判失真。"""
    out: set[str] = set()
    for match in _IDENTITY_RE.finditer(str(text or "")):
        out.add("ID:" + _normalize_identity(match.group(1)))
    return out


def _scope_tokens(text: str) -> set[str]:
    """范围/参与方式归一为 `scope:组名`；同义改写同组，跨组才判失真。"""
    out: set[str] = set()
    for match in _SCOPE_RE.finditer(str(text or "").lower()):
        out.add("scope:" + _SCOPE_LABELS[int(match.lastgroup[1:])])
    return out


def _plus_split(token: str) -> list[str]:
    """复合技术名按 + 拆成独立事实令牌：Python+MySQL → python / mysql。
    仅两侧都≥2 字符才拆，C++ / C# 这类语言名保持整体，不被拆成单个字母。"""
    if "+" not in token:
        return [token]
    parts = [p for p in token.split("+") if p]
    if len(parts) >= 2 and all(len(p) >= 2 for p in parts):
        return parts
    return [token]


def _fact_fingerprint(text: str, *, soft: bool = False,
                      actions: bool = False) -> set[str]:
    """事实令牌：数字 / 技术名词 / 引号专名。

    soft=True 纳入中文「结果」组（提升 / 防止）、身份词（学习委员 / 学委）与
    范围词（全部 / 部分、独立 / 参与），全部按语义对立组归一——用于润色真实性判定；
    actions=True 只纳入中文「动作」同义组（负责 / 开发 …），用于判断话术骨架是否生效。
    动作组不再当必须保留的事实——「图书馆管理系统」里的「管理」会被误认成动作令牌，
    换一种说法就误判丢事实。面试报告等硬闸门保持默认，完全不纳入中文组。
    """
    value = str(text or "")
    facts: set[str] = set()
    for match in _FACT_RE.finditer(value):
        for piece in _plus_split(match.group(0)):
            facts.add(piece.lower())
    if soft or actions:
        for match in _CN_FACT_RE.finditer(value):
            label = _CN_FACT_LABELS[int(match.lastgroup[1:])]
            if (soft and label in _RES_LABELS) or (actions and label in _ACT_LABELS):
                facts.add(label)
    if soft:
        # 身份 / 范围限定词：同义归一，跨组（独立→参与、学习委员→文艺委员）才算失真。
        facts |= _identity_token(value)
        facts |= _scope_tokens(value)
    return facts


def _skeleton_hit(text: str, pattern: str) -> bool:
    """输出是否真的按话术骨架改写：骨架非槽位片段里的动作组，
    在输出里以同义动作（负责→主导、开发→搭建）出现即算生效。"""
    if not pattern:
        return False
    output_actions = _fact_fingerprint(text, actions=True)
    for part in _SLOT_RE.split(str(pattern or "")):
        if _fact_fingerprint(part, actions=True) & output_actions:
            return True
    return False


def _align_polish(data: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """把模型输出对齐到输入：缺条补齐、多余截断、事实丢失才回退原文。

    4B 本地模型常把两条经历合并成一条；润色本身趋简，按长度回退会让真改写
    永远看不到。这里只校验原文里的事实令牌是否还在：事实齐全就采用改写，
    允许表达更短；只有事实被抹掉才确定性回退到浏览器已脱敏的输入原文。
    """
    polished = data.get("polished")
    if not isinstance(polished, dict):
        polished = {}

    def text(value: Any, limit: int) -> str:
        return str(value or "").strip()[:limit]

    sources = [text(item, 1200) for item in list(payload.get("experiences") or [])[:20]]
    outputs = [text(item, 1200) for item in list(polished.get("experiences") or [])]

    compressed: list[str] = []
    # 逐条改写时每条经历配一条骨架（index % len），对齐层用同一口径判定话术是否生效。
    patterns = _line_patterns(payload.get("phrase_examples"))

    def keep(source: str, output: str, field: str, pattern: str = "") -> str:
        # 真实性优先：结果令牌 / 数字 / 专名 / 引号实体缺一个就回退原文，话术不豁免。
        if (not output or (output in source and output != source) or
                _fact_fingerprint(source, soft=True) - _fact_fingerprint(output, soft=True)):
            return source
        # 长度闸门：短于原文 70% 原本一律回退。若本次确实按话术骨架改写（骨架动作词
        # 以同义形式出现在输出里），视为受控精简并采纳；未命中骨架仍回退，防止模型乱删。
        too_short = len(source) >= 20 and len(output) < len(source) * 0.7
        if too_short and not _skeleton_hit(output, pattern):
            compressed.append(field)
            return source
        return output

    polished["experiences"] = [
        keep(sources[index], outputs[index] if index < len(outputs) else "",
             "experiences[%d]" % index,
             patterns[index % len(patterns)] if patterns else "")
        for index in range(len(sources))
    ]
    for key, limit in (("summary", 1200), ("skills", 1200)):
        source = text(payload.get(key), limit)
        polished[key] = keep(source, text(polished.get(key), limit), key)
    # 模型把技能写成 ... / 无 / 纯标点时直接清空，导出端据此隐藏整个章节。
    polished["skills"] = skill_text.normalize_skills(polished.get("skills", ""))

    # 4B 模型偶尔忽略「模糊措辞必须诊断」：这里做确定性兜底，只补诊断不改事实。
    if not data.get("diagnostics"):
        blob = str(payload.get("summary") or "") + " " + " ".join(
            str(x or "") for x in list(payload.get("experiences") or [])[:20])
        vague = next((w for w in ("做了一些", "整理了一下", "一些练习", "比较感兴趣",
                                  "参与过", "负责过") if w in blob), None)
        if vague:
            data["diagnostics"] = [{
                "type": "no_evidence", "field": "summary", "quote": vague,
                "suggestion": "补充具体动作、方法与可核对结果，不要只写模糊描述（不能替你编数字）",
                "actionable": True,
            }]
    if compressed:
        diagnostics = data.get("diagnostics")
        diagnostics = list(diagnostics) if isinstance(diagnostics, list) else []
        diagnostics.append({
            "type": "compressed", "field": "、".join(compressed[:6]), "quote": "",
            "suggestion": "改写短于原文 30%，已保留原文；如需精简请手工删改，不要由模型替你删掉动作与结果",
            "actionable": True,
        })
        data["diagnostics"] = diagnostics
    data["polished"] = polished
    return data


def polish(payload: dict[str, Any]) -> dict[str, Any]:
    """本地润色：概述 / 每条经历 / 技能各一次短调用，代码再装回原 schema。

    全部短调用都失败时如实抛错（不伪装成改写成功）；个别条目失败只回退该条原文，
    由 _align_polish 统一做事实验证与诊断兜底。
    """
    if not isinstance(payload, dict):
        raise LocalVLMUnavailable("PAYLOAD_NOT_SERIALIZABLE")
    try:
        json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        raise LocalVLMUnavailable("PAYLOAD_NOT_SERIALIZABLE") from None

    summary = str(payload.get("summary") or "").strip()[:1200]
    sources = [str(x or "").strip()[:1200] for x in list(payload.get("experiences") or [])[:20]]
    skills = str(payload.get("skills") or "").strip()[:1200]
    items: list[tuple[str, str]] = []
    if summary:
        items.append(("summary", summary))
    for index, source in enumerate(sources):
        if source:
            items.append(("experiences[%d]" % index, source))
    if skills:
        items.append(("skills", skills))

    patterns = _line_patterns(payload.get("phrase_examples"))
    results: dict[str, str] = {}
    last_error: LocalVLMUnavailable | None = None
    failed = 0
    for index, (key, source) in enumerate(items):
        # 范式只对经历有意义；概述 / 技能不喂骨架，避免把技能名硬套成句式。
        pattern = (patterns[index % len(patterns)]
                   if patterns and key.startswith("experiences[") else "")
        try:
            results[key] = _rewrite_line(source, pattern)
        except LocalVLMUnavailable as exc:
            last_error = exc
            failed += 1
            results[key] = source
    if last_error is not None and failed == len(items):
        raise last_error

    return assemble_polish(
        payload,
        results.get("summary", summary),
        [results.get("experiences[%d]" % i, source) for i, source in enumerate(sources)],
        results.get("skills", skills),
        deep_layout=bool(payload.get("deep_layout")),
    )


def coerce_profile(data: dict[str, Any]) -> dict[str, Any]:
    """把本地 VLM 的语义抽取结果收敛成与 to_coarse_job_profile 一致的岗位字段，
    并做输出 fail-closed：命中 PII / 画像词 / 越界字段整批拒绝。"""
    allowed_mime = None
    # 字段白名单：只保留岗位颗粒度字段，杜绝模型夹带身份 / 评分字段
    target = str(data.get("target_role") or "")[:40]
    salary = str(data.get("salary_expectation") or "")[:30]
    major = str(data.get("major") or "")[:40]
    education = str(data.get("education") or "")[:40]
    certs = [str(x)[:40] for x in (data.get("certificates") or []) if isinstance(x, str)][:20]
    honors = [str(x)[:40] for x in (data.get("honors") or []) if isinstance(x, str)][:20]
    # 占位符（... / 无 / 暂无 / 未填写 / 纯标点）不算技能，解析阶段就清掉。
    skills_raw = skill_text.normalize_skills(
        [str(x)[:60] for x in (data.get("skills") or []) if isinstance(x, str)],
        as_list=True)[:24]
    # 工作经历 / 项目经历分开存，导出时各填各的章节，不再把同一段塞两遍。
    # experience_context 仍保留两者合集，供面试 / 洞察等旧链路使用。
    # 解析阶段放宽到 1200 字 / 20 条，避免长项目在入库前就被截断；
    # 导出请求仍由前端限到 16 条（历史 BAD_REQUEST 修复），两处上限互不冲突。
    work_raw = [str(x)[:1200] for x in (data.get("experience_context") or []) if isinstance(x, str)][:20]
    proj_raw = [str(x)[:1200] for x in (data.get("project_context") or []) if isinstance(x, str)][:20]
    # 单位名保留原文真名：一条链路直通，画像 / 润色 / 导出三处一致，不存在「还原漏掉」。
    # 隐私边界靠「不落盘 / 不外发 / no-store」保证，不做链路内脱敏-还原。
    # 兜底：本机小模型偶尔把项目全写进 experience_context，project_context 留空。
    # 只做「章节分流」，不改变事实；按原文里的项目特征词把这类条目移到项目字段。
    if not proj_raw:
        project_hint = re.compile(r"(项目|系统|平台|小程序|机器人|网站|APP|基于.{0,24}(实现|开发|搭建)|服务\s*\d+)", re.I)
        moved = [x for x in work_raw if project_hint.search(x)]
        if moved:
            proj_raw = moved[:20]
            work_raw = [x for x in work_raw if x not in set(moved)]
    exp_raw = (work_raw + proj_raw)[:20]
    level = str(data.get("level_hint") or "unspecified")
    if level not in ("junior", "senior", "unspecified"):
        level = "unspecified"

    # 技能方向 = 粗粒度类别 + 模型识别出的具体技术栈原词。
    # 用户要的是「各个技术栈」都保留，不能只留合并后的大类（PyTorch/TensorFlow/CNN
    # 不该被压成一条「机器学习」）。先做词典归类，再把未被类别字面覆盖的具体栈词补进去。
    known: list[dict[str, str]] = []
    seen_cat: set[str] = set()
    covered_words: set[str] = set()   # 已被某个类别字面命中的原词，避免重复
    for w in skills_raw:
        low = w.lower()
        for s in user_jd.SKILLS:
            if s["name"] in seen_cat:
                continue
            if low == s["name"].lower() or any(k in low for k in s["words"]):
                known.append({"name": s["name"], "category": s["cat"], "level": "mentioned"})
                seen_cat.add(s["name"])
                covered_words.add(w)
                break
    # 具体技术栈原词：模型输出的、且不是某个类别名本身的，全部保留为 stack 项。
    # 仅剔除已被类别语义覆盖的泛化词（机器学习/深度学习等），保留真正的技术栈名。
    cat_names_l = {s["name"].lower() for s in user_jd.SKILLS}
    generic_words = {"机器学习", "深度学习", "自然语言处理", "数据分析", "数据处理",
                     "编程", "开发", "工程技术", "算法"}
    seen_stack: set[str] = {s["name"].lower() for s in known}
    stacks: list[dict[str, str]] = []
    for w in skills_raw:
        key = w.lower().strip()
        if (not w or w in covered_words or key in seen_stack or key in cat_names_l
                or w.strip() in generic_words):
            continue
        stacks.append({"name": w, "category": "stack", "level": "mentioned"})
        seen_stack.add(key)
    skill_areas = known + stacks
    names = [s["name"] for s in skill_areas[:16]] or skills_raw[:12]
    summary = ("该简历大致涉及 %s 等技能方向（本地模型抽取的粗粒度岗位信息，"
               "不含个人信息与能力评估）。" % ("、".join(names) if names else "通用方向"))

    context_parts: list[str] = []
    if target:
        context_parts.append("求职意向：" + target)
    if salary:
        context_parts.append("薪资意向（用户自填，仅作约束不预测）：" + salary)
    if major:
        context_parts.append("专业：" + major)
    if education:
        context_parts.append("学历：" + education)
    if exp_raw:
        context_parts.append("项目/实习上下文：" + "；".join(exp_raw[:5]))
    if certs:
        context_parts.append("证书：" + "、".join(certs))
    if honors:
        context_parts.append("荣誉/奖项：" + "、".join(honors))
    if skill_areas:
        context_parts.append("技能方向：" + "、".join(names))
    if level != "unspecified":
        context_parts.append("级别：" + level)
    expert_context = "；".join(context_parts)[:1400]

    profile = {
        "job_title_hint": target,
        "target_role": target,
        "salary_expectation": salary,
        "major": major,
        "education": education,
        "certificates": certs,
        "honors": honors,
        "experience_context": exp_raw,
        # 简历润色页按这两个字段分别回填「工作经历」与「项目经历」，互不重复。
        "work_context": work_raw,
        "project_context": proj_raw,
        "skill_areas": skill_areas[:20],
        "level_hint": level,
        "coarse_summary": summary,
        "expert_context": expert_context,
        "source_lines_kept": 0,
    }
    # fail-closed：任一字段含 PII 或画像语义，整批拒绝
    if privacy.scan_pii(profile) or job_info._PROFILING_WORDS.search(str(profile)):
        raise job_info.JobInfoRejected("OUTPUT_CONTAINS_PERSONAL_OR_PROFILING_DATA")
    profile["policy"] = {
        "pii_extraction": False, "pii_to_store": False,
        "user_profiling_in_this_path": False, "user_profiling_project_wide": True,
        "profiling_path": job_info.POLICY["profiling_path"],
        "raw_text_returned": False, "output_scope": job_info.POLICY["output_scope"],
        "expert_context_scope": "仅本次请求内作为专家解读上下文；不写向量库、不落盘",
        "user_data_vectorized": False,
    }
    return profile


# 政治面貌是枚举型事实：原文没写就只能留空，不能凭应届生 / 年龄猜测。
# 只做代码侧原文锚定，不给抽取 prompt 增加规则（规则越长模型越会照抄成幻觉）。
_POLITICS_TERMS = (
    "中共预备党员", "中共党员", "预备党员", "共青团员", "团员", "群众",
    "无党派人士", "民主党派", "民革党员", "民盟盟员", "民建会员", "民进会员",
    "农工党党员", "致公党党员", "九三学社社员", "台盟盟员",
)


def _grounded_politics(value: str, raw_text: str) -> str:
    """有原文时只保留原文明确出现的政治面貌；图片模式无原文则只收窄到标准词。"""
    if not value:
        return ""
    if not raw_text:
        return next((term for term in _POLITICS_TERMS if term in value), "")
    raw = re.sub(r"\s+", "", raw_text)
    for term in _POLITICS_TERMS:
        if term in value and term in raw:
            return term
    # 模型没照抄但原文写了：以原文为准取明确出现的标准词，不凭模型猜测。
    for term in _POLITICS_TERMS:
        if term in raw:
            return term
    return ""


# 年龄同政治面貌：是原文型事实，不能凭出生年份 / 应届身份推算。
# 只做代码侧原文锚定，不给抽取 prompt 继续加规则。
_AGE_VALUE_RE = re.compile(r"(\d{1,3})\s*(周岁|岁)?")
_AGE_IN_RAW_RE = re.compile(r"(\d{1,3})(周岁|岁)")
_AGE_LABEL_RAW_RE = re.compile(r"(?:年龄|Age|age)\s*[:：]?\s*(\d{1,3})(周岁|岁)?")


def _grounded_age(value: str, raw_text: str) -> str:
    """有原文时完全以原文明确出现的年龄为准；图片模式无原文则只收窄到数字年龄格式。"""
    if not value:
        return ""
    v = re.sub(r"^(?:年龄|Age|age)[:：]", "", re.sub(r"\s+", "", str(value)))
    m = _AGE_VALUE_RE.search(v)
    if not m:
        return ""
    num, unit = m.group(1), m.group(2) or ""
    # 挡住把身份证 / 手机号片段当成年龄的情况
    if not 10 <= int(num) <= 100:
        return ""
    if not raw_text:
        return f"{num}{unit or '岁'}"
    raw = re.sub(r"\s+", "", raw_text)
    # 原文写了就以原文为准，不要求模型照抄（模型猜的数字可能和原文不同）
    for hit in _AGE_IN_RAW_RE.finditer(raw):
        if 10 <= int(hit.group(1)) <= 100:
            return f"{hit.group(1)}{hit.group(2)}"
    for hit in _AGE_LABEL_RAW_RE.finditer(raw):
        if 10 <= int(hit.group(1)) <= 100:
            return f"{hit.group(1)}{hit.group(2) or '岁'}"
    return ""


def coerce_identity(data: dict[str, Any], raw_text: str = "") -> dict[str, str]:
    """从本机解析结果里取出身份 / 自述字段，单独回填「简历润色」输入框。

    与 coerce_profile 严格隔离：这些字段不进画像、不进 RAG / 专家 / 向量库、
    不落盘、不进审计，仅作为本次内存响应回到用户自己的浏览器。长度按导出白名单收敛。
    contact 保留电话 / 邮箱原文兼容旧链路；phone / email 单独拆出供导出填空。
    raw_text 非空时对政治面貌、年龄做原文锚定，挡掉模型凭空补填。
    """
    def clean(key: str, limit: int) -> str:
        value = str(data.get(key) or "").strip()
        # 去掉模型偶发的 markdown 包裹与首尾引号，不改写内容本身
        value = re.sub(r"^[\s\"'`]+|[\s\"'`]+$", "", value)
        return value[:limit]

    contact = clean("contact", 160)
    phone = clean("phone", 40)
    email = clean("email", 80)
    # 小模型有时只给组合串：按原文里的「/」「，」拆开，不推断、不改写。
    if contact and (not phone or not email):
        for part in re.split(r"\s*[/，,；;]\s*", contact):
            part = part.strip()
            if not part:
                continue
            if "@" in part and not email:
                email = part[:80]
            elif re.fullmatch(r"1[3-9]\d{9}", part) and not phone:
                phone = part[:40]
    return {
        "name": clean("name", 80),
        "contact": contact,
        "phone": phone,
        "email": email,
        "school": clean("school", 80),
        "age": _grounded_age(clean("age", 80), raw_text),
        "politics": _grounded_politics(clean("politics", 80), raw_text),
        "summary": clean("summary", 1200),
    }


def coerce_education(data: dict[str, Any]) -> dict[str, str]:
    """教育细节走独立回填通道：画像只留学历层次，学校 / 时间 / 课程不进画像。"""
    def clean(key: str, limit: int) -> str:
        value = re.sub(r"^[\s\"'`]+|[\s\"'`]+$", "", str(data.get(key) or "").strip())
        # 原文的项目符号只属于列表排版，不是事实；回填输入框时就去掉，避免导出时残留黑点。
        value = re.sub(r"(?m)^\s*[•·●▪]\s*", "", value)
        return value[:limit]
    return {"level": clean("education", 40), "detail": clean("education_detail", 1200)}


def unavailable_message(code: str) -> str:
    return {
        "UNREACHABLE": "本机 Ollama 服务未启动或连接中断，请确认服务在运行后重试",
        "TIMEOUT": "本机模型处理超时（GPU 繁忙或内容过长），请稍后重试或改用文本粘贴",
        "CONTEXT_TOO_LONG": "图片或文本过长，超出本机模型上下文；请上传更清晰的简历截图或改用文本粘贴",
        "MODEL_HTTP_400": "本机模型拒绝了请求（多为图片过大），请换更小的图片或改用文本粘贴",
        "ENDPOINT_NOT_LOOPBACK": "本地模型端点被配置为非本机地址，已拒绝以防数据外发",
        "IMAGE_MISSING": "未提供图片数据",
        "IMAGE_MIME_UNSUPPORTED": "图片格式不支持",
        "NOT_JSON": "模型未返回合法结构化结果",
        "SCHEMA_VALIDATION_FAILED": "模型输出未通过结构化校验",
        "UNKNOWN_TASK": "不支持的本地模型任务",
        "LOCAL_VLM_ERROR": "本机模型调用异常，请重试；若持续失败请把下方错误码发给管理员",
    }.get(code, "本地模型调用失败")
