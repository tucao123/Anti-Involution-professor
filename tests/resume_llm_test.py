#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双模式回归：去标识化 / 本地回填 / 显式降级 / 字段补齐闸门。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

import llm  # noqa: E402
import local_vlm  # noqa: E402
import privacy  # noqa: E402
import resume_llm  # noqa: E402
import server  # noqa: E402
import skill_text  # noqa: E402

PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, detail)


CONN = {"api_key": "sk-test-key-0123456789", "base_url": "https://example.com/v1",
        "model": "test-model", "timeout": 30}
PAYLOAD = {"target_role": "数据分析", "summary": "熟悉 Python 与 SQL",
           "experiences": [], "skills": "Python、SQL"}
# 逐条短 prompt：每次调用只回一句改写结果，整份 JSON 由代码组装。
RAW = {"text": "熟悉 Python 与 SQL"}


def test_deidentify():
    payload = {"resume_text": "姓名：龙友燕 电话19562554656 邮箱2694997753@qq.com 洛阳理工学院 某某科技有限公司",
               "summary": "在洛阳理工学院学习"}
    safe, mapping = resume_llm.deidentify(payload)
    ok("PII 与单位名已占位", not privacy.scan_pii(safe) and "〔学校" in str(safe), str(safe))
    ok("原文键改为 content", "content" in safe and "resume_text" not in safe, str(safe))
    ok("回填后与原文一致", "龙友燕" in str(resume_llm.restore(safe, mapping)) and
       "洛阳理工学院" in str(resume_llm.restore(safe, mapping)), str(mapping))


def test_modes():
    # 本地模式断言聚焦「不外发 + mode 标记」，mock 掉真实模型调用（单元测试不依赖 Ollama）
    with patch.object(resume_llm.llm, "generate", side_effect=AssertionError("should not call api")), \
         patch.object(resume_llm.local_vlm, "polish", return_value={"polished": {}, "diagnosis": []}):
        local = resume_llm.run("resume_polish", dict(PAYLOAD), mode="local")
    ok("本地模式不外发", local["model_mode"] == "local" and local["fallback_reason"] is None)

    # 关闭项目方过渡 API 后，无用户自带 API 必须明确拒绝（正式部署的默认行为）
    with patch.object(resume_llm, "OWNER_API_ENABLED", False):
        for opt, code in (({}, "USER_LLM_NOT_CONFIGURED"),
                          ({"connection": CONN}, "OUTBOUND_CONSENT_REQUIRED")):
            try:
                resume_llm.run("resume_polish", dict(PAYLOAD), mode="api", **opt)
                ok("缺少条件应报错 " + code, False)
            except resume_llm.ResumeLLMError as exc:
                ok("缺少条件应报错 " + code, str(exc) == code, str(exc))

    try:
        resume_llm.run("resume_extract_image", dict(PAYLOAD), mode="api",
                       connection=CONN, consent=True)
        ok("图片线上模式明确拒绝", False)
    except resume_llm.ResumeLLMError as exc:
        ok("图片线上模式明确拒绝", str(exc) == "API_IMAGE_UNSUPPORTED", str(exc))

    with patch.object(resume_llm.llm, "generate", return_value=RAW) as gen:
        result = resume_llm.run("resume_polish", dict(PAYLOAD), mode="api",
                                connection=CONN, consent=True)
    ok("线上模式产出契约一致", result["model_mode"] == "api" and
       result["data"]["polished"]["summary"] == "熟悉 Python 与 SQL" and
       result["data"]["polished"]["experiences"] == [] and
       result["data"]["layout_plan"]["version"] == "layout_plan_v1", str(result))
    ok("逐条短 prompt 按字段分别调用", gen.call_count == 2 and
       all(gen.call_args_list[i].args[0] == "resume_polish_line" for i in range(2)),
       str(gen.call_args_list))
    ok("线上出网载荷已去标识化", "resume_text" not in str(gen.call_args), str(gen.call_args))
    ok("用户 API 凭证标注为 user",
       result["llm_status"]["api"]["credential"] == "user", str(result["llm_status"]))

    with patch.object(resume_llm.llm, "generate", return_value=RAW) as gen:
        multi = resume_llm.run("resume_polish",
                               {**PAYLOAD, "experiences": ["用 SQL 分组统计", "整理报表"]},
                               mode="api", connection=CONN, consent=True)
    ok("经历逐条调用后仍按原条数组装", gen.call_count == 4 and
       len(multi["data"]["polished"]["experiences"]) == 2, str(gen.call_args_list))

    with patch.object(resume_llm.llm, "qwen_gate", return_value={"can_call_chat": True, "model": "qwen-plus"}), \
         patch.object(resume_llm.llm, "generate", return_value=RAW) as gen:
        owner = resume_llm.run("resume_polish", dict(PAYLOAD), mode="api", consent=True)
    ok("项目方过渡 API 走服务端凭证（connection=None）", gen.call_args.kwargs.get("connection") is None,
       str(gen.call_args))
    ok("项目方 API 凭证标注为 owner 且不外发个人配置",
       owner["model_mode"] == "api" and owner["llm_status"]["api"]["credential"] == "owner"
       and owner["llm_status"]["api"]["model"] == "qwen-plus", str(owner["llm_status"]))
    with patch.object(resume_llm.llm, "qwen_gate", return_value={"can_call_chat": True}), \
         patch.object(resume_llm.llm, "generate", side_effect=AssertionError("consent bypass")):
        try:
            resume_llm.run("resume_polish", dict(PAYLOAD), mode="api")
            ok("项目方 API 仍需外发同意", False)
        except resume_llm.ResumeLLMError as exc:
            ok("项目方 API 仍需外发同意", str(exc) == "OUTBOUND_CONSENT_REQUIRED", str(exc))

    with patch.object(resume_llm.llm, "generate", side_effect=llm.LLMUnavailable("UPSTREAM_UNREACHABLE")), \
         patch.object(resume_llm.local_vlm, "polish", return_value={"polished": {}, "diagnosis": []}):
        try:
            resume_llm.run("resume_polish", dict(PAYLOAD), mode="api",
                           connection=CONN, consent=True)
            ok("无勾选不得静默降级", False)
        except resume_llm.ResumeLLMError as exc:
            ok("无勾选不得静默降级", str(exc) == "UPSTREAM_UNREACHABLE", str(exc))
        fallback = resume_llm.run("resume_polish", dict(PAYLOAD), mode="api",
                                  connection=CONN, consent=True, auto_fallback=True)
    ok("显式勾选才自动降级", fallback["model_mode"] == "local" and
       fallback["fallback_reason"] == "UPSTREAM_UNREACHABLE", str(fallback))


def test_field_gate():
    cleaned = skill_text.normalize_fields({"summary": "...", "skills": "无",
                                           "experiences": ["...", "做了统计"], "name": "张三"})
    ok("占位字段清洗且身份不变", cleaned["summary"] == "" and cleaned["skills"] == "" and
       cleaned["experiences"] == ["做了统计"] and cleaned["name"] == "张三", str(cleaned))
    empty_missing = skill_text.missing_fields({"summary": "", "skills": ""})
    ok("内容全空才报缺失", "summary" in empty_missing and "skills" in empty_missing,
       str(empty_missing))
    ok("有内容不阻断", not skill_text.missing_fields({"summary": "做了统计", "skills": ""}))


def test_http():
    client = TestClient(server.app)
    r = client.get("/api/resume/model-status")
    ok("模型状态接口 200", r.status_code == 200 and "default_mode" in r.json(), r.text[:200])
    st = r.json()
    ok("过渡期状态标注项目方 API", st["api"]["credential"] in ("owner", "user") and
       "owner_api" in st["api"] and "owner_api_enabled" in st, r.text[:200])
    with patch.object(resume_llm, "OWNER_API_ENABLED", False):
        r = client.post("/api/resume-polish", json={"target_role": "测试", **PAYLOAD,
                                                    "model_mode": "api", "outbound_consent": True})
    ok("关闭过渡后未配置 API 明确报错", r.status_code == 400 and
       r.json().get("error") == "USER_LLM_NOT_CONFIGURED", r.text[:200])
    with patch.object(resume_llm.llm, "qwen_gate", return_value={"can_call_chat": True, "model": "qwen-plus"}), \
         patch.object(resume_llm.llm, "generate", return_value=RAW):
        r = client.post("/api/resume-polish", json={"target_role": "测试", **PAYLOAD,
                                                    "model_mode": "api", "outbound_consent": True})
    ok("过渡期项目方 API 可用且凭证标注 owner", r.status_code == 200 and
       r.json().get("llm_status", {}).get("api", {}).get("credential") == "owner", r.text[:200])
    # 本地模式 HTTP 断言聚焦路由与 mode 标记，mock 掉真实模型（单元测试不依赖 Ollama）
    with patch.object(local_vlm, "polish", return_value={"polished": {}, "diagnosis": []}):
        r = client.post("/api/resume-polish", json={"target_role": "测试", **PAYLOAD,
                                                    "model_mode": "local"})
    ok("本地模式仍可用", r.status_code == 200 and r.json().get("model_mode") == "local", r.text[:200])


test_deidentify()
test_modes()
test_field_gate()
test_http()

print("\n=== resume_llm_test: PASS %d FAIL %d ===" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
