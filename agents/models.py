#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模型层：init_chat_model 统一建模（用户自带优先 / 服务端 qwen 兜底）。

只做 LangChain 抽象；真实凭据解析仍复用 llm.generate 的校验逻辑与 secure_config，
不新增外发渠道、不回显密钥。国产兼容端点不支持 structured output / tool calling 时，
由 fallback.py 回退到 llm.generate 的文本解析链路。
"""
from __future__ import annotations

import time
from typing import Any

from secure_config import cfg, qwen_gate, secret


def resolve_credential(connection: dict[str, Any] | None) -> dict[str, Any] | None:
    """解析可用凭据，返回模型参数；失败返回 None（调用方降级 legacy）。

    connection 为登录用户个人空间自带配置，优先使用；否则回落到服务端 qwen。
    校验规则与 llm.generate 完全一致（端点必须 https 或本机回环）。
    """
    if connection:
        key = str(connection.get("api_key") or "")
        base = str(connection.get("base_url") or "").rstrip("/")
        model = str(connection.get("model") or "")
        timeout = int(connection.get("timeout") or 30)
        if not (key and base.startswith(("https://", "http://127.0.0.1", "http://localhost"))
                and model and 3 <= timeout <= 180):
            return None
        return {"api_key": key, "base_url": base, "model": model,
                "timeout": timeout, "scope": "user"}

    if not qwen_gate()["can_call_chat"]:
        return None
    key = secret("QWEN_API_KEY") or ""
    base = cfg.get("QWEN_BASE_URL").rstrip("/")
    model = cfg.get("QWEN_MODEL")
    timeout = cfg.integer("QWEN_TIMEOUT", 30)
    if not (key and base and model):
        return None
    return {"api_key": key, "base_url": base, "model": model,
            "timeout": timeout, "scope": "server"}


def build_chat_model(cred: dict[str, Any], temperature: float = 0.4):
    """用 OpenAI 兼容协议构造 ChatOpenAI；失败抛异常交调用方降级。

    response_format 不在这里手写：由 with_structured_output(method="json_schema")
    按 Pydantic schema 自动生成并交给服务端强制约束（见 structured_call）。
    """
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        api_key=cred["api_key"],
        base_url=cred["base_url"],  # OpenAI 兼容 base URL，SDK 自行补 /chat/completions
        model=cred["model"],
        temperature=temperature,
        timeout=cred["timeout"],
        # 上游 qwen-plus 偶发超时/限流是瞬时抖动，重试一次即可恢复；
        # 0 会让首次抖动直接走 legacy 降级，用户看到「离线演示模式」。
        max_retries=1,
    )


def structured_call(task: str, system_prompt: str, instruction: str, payload: dict[str, Any],
                    connection: dict[str, Any] | None = None) -> dict[str, Any]:
    """主路径：LangChain with_structured_output(json_schema) + Pydantic 强类型约束。

    服务端 qwen(compatible-mode) 与支持 structured outputs 的 OpenAI 端点一律走此路径：
    schema 交给服务端强制约束并返回 Pydantic 实例，不再手写 response_format / 自己解析字段。
    外发闸门、术语替换等合规逻辑仍复用 llm，绝不绕过。
    返回 {"ok":bool, "data":dict, "provider":str, "model":str, "reason":str}。
    只有真正不可用（端点不支持 / 网络失败 / 解析异常）才返回 ok=False 交 legacy 降级。
    """
    cred = resolve_credential(connection)
    if not cred:
        return {"ok": False, "reason": "NO_CREDENTIAL"}
    import llm
    schema = llm.SCHEMAS.get(task)
    if not schema:
        return {"ok": False, "reason": "UNKNOWN_TASK"}
    model_requested = False   # 只有真正向端点发起请求才登记网关状态，避免闸门拦截误判端点不可用
    try:
        # 外发闸门：与 legacy 同一套 PII/C 级拦截，绝不绕过
        llm.assert_outbound_safe(payload)
        # learning_path 固定 0 温度：输入锚定后同输入必须同输出，避免同一简历每次换一批内容
        model = build_chat_model(cred, temperature=(
            0.0 if task == "learning_path" else (0.25 if task == "insight" else 0.4)))
        # json_schema = OpenAI Structured Output API：schema 由服务端强制，
        # 返回的是 Pydantic 实例（而非靠 prompt 约定的 json_mode）。
        structured = model.with_structured_output(schema, method="json_schema")
        user_content = __import__("json").dumps(
            {"task": task, "instructions": instruction,
             "output_schema": schema.model_json_schema(), "payload": payload},
            ensure_ascii=False,
        ) + "\n请严格按 output_schema 以 JSON 格式输出。"
        model_requested = True
        result = structured.invoke([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ])
        data = result.model_dump() if hasattr(result, "model_dump") else dict(result)
        # 结构化输出已是 Pydantic 实例，这里再过一次现有校验（术语替换/裁剪）保持等价
        data = llm.validate_output(task, data)
        # 请求成功且校验通过后登记，与 legacy 路径一致，last_call_ok 才反映端点真实可用性
        llm.note_qwen_call(True)
        # provider 语义与 legacy llm_route 保持一致：服务端="qwen"、用户自带=其 provider；
        # 凭据来源单独放 credential_scope（"server"/"user"），不混进 provider 字段。
        provider = (connection or {}).get("provider", "qwen") if connection else "qwen"
        return {"ok": True, "data": data, "provider": provider,
                "credential_scope": cred["scope"], "model": cred["model"]}
    except Exception as exc:
        # 只登记真实请求的结果；闸门/配置类异常（model_requested=False）不污染端点状态
        if model_requested:
            llm.note_qwen_call(False)
        return {"ok": False, "reason": type(exc).__name__, "error": str(exc)[:120]}


def status() -> dict[str, Any]:
    cred = resolve_credential(None)
    return {
        "langchain_model": "ChatOpenAI (OpenAI-compatible)",
        "server_credential": bool(cred),
        "server_model": cred["model"] if cred else None,
        "structured_output": True,
        "structured_method": "json_schema (server-enforced)",
        "support_structured_output": bool(cred),
    }
