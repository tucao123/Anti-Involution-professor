#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历润色单测：DOCX 模板白名单 / 管理员鉴权 / PII 双向闸门 / 本地链路 / 诊断结构。"""
from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth
import local_vlm
import phrase_cards
import privacy
import resume_templates as rt
import server
from fastapi.testclient import TestClient
from routers import resume as resume_router

PASS = 0
FAIL = 0
META = {"id": "classic_test", "name": "测试模板", "description": "单页", "enabled": True}


def make_docx(text="{{name}} {{target_role}} {{summary}} {{experiences}} {{skills}}"):
    """造一个最小合法 DOCX，占位符作为普通文本写入。"""
    import docx_template as dt
    from docx import Document
    d = Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    raw = buf.getvalue()
    assert dt.scan(raw), "测试样本未扫描到占位符"
    return raw


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def main():
    rt.ROOT = Path(tempfile.mkdtemp(prefix="zhiyin-tpl-"))
    docx = make_docx()
    meta = rt.save_docx(META, docx)
    ok("模板保存与元信息", meta["id"] == "classic_test" and meta["format"] == "docx"
       and len(rt.list_enabled()) == 1)
    ok("同名 id 更新而非重复", rt.save_docx({**META, "name": "改名"}, docx)["name"] == "改名"
       and len(rt.list_all()) == 1)
    for label, bad in (("非法文件头", b"NOT_A_ZIP"),
                       ("未知占位符", make_docx("{{secret}}"))):
        try:
            rt.save_docx({**META, "id": "bad_tpl"}, bad)
            ok(label + "被拒绝", False, "被接受了")
        except rt.TemplateRejected:
            ok(label + "被拒绝", True)
    ok("路径穿越 id 被拒绝", rt.read("../etc/passwd") is None)
    ok("停用后用户侧不可见", rt.toggle("classic_test", False)["enabled"] is False
       and rt.list_enabled() == [])
    rt.toggle("classic_test", True)
    ok("删除模板生效", rt.delete("classic_test") and rt.list_all() == [])

    # 管理接口鉴权：required 模式下匿名 / 个人被拦，管理员放行
    admin_hash = auth.make_admin_hash("StrongPass2026")
    write_paths = ["/api/admin/resume-templates/upload", "/api/admin/resume-templates/delete",
                   "/api/admin/resume-templates/toggle"]
    with patch.object(auth, "mode", return_value="required"):
        anon = TestClient(server.app)
        for path in write_paths:
            resp = anon.post(path, json={})
            ok("匿名写管理模板 401 " + path.rsplit("/", 1)[-1],
               resp.status_code == 401 and resp.json().get("error") == "AUTH_REQUIRED",
               str(resp.status_code))
        resp = anon.get("/api/admin/resume-templates")
        ok("匿名读模板 403", resp.status_code == 403 and resp.json().get("error") == "ADMIN_REQUIRED",
           str(resp.status_code))

        personal = TestClient(server.app)
        from auth_test_helper import register_session
        register_session(personal, tag="pol")
        for path in write_paths:
            resp = personal.post(path, json={})
            ok("个人写管理模板 403 " + path.rsplit("/", 1)[-1],
               resp.status_code == 403 and resp.json().get("error") == "FORBIDDEN", str(resp.status_code))
        ok("用户侧可读已启用模板", personal.get("/api/resume-templates").status_code == 200)

        def _secret(key):
            return admin_hash if key == "ADMIN_PASSWORD_HASH" else None

        with patch("auth.secure_config.secret", side_effect=_secret):
            admin = TestClient(server.app)
            lg = admin.post("/api/auth/admin/login", json={"password": "StrongPass2026"})
            ok("管理员登录", lg.status_code == 200 and lg.json()["role"] == "admin")
            resp = admin.post("/api/admin/resume-templates/upload",
                              data={"id": "classic_test", "name": "测试模板", "enabled": "true"},
                              files={"file": ("tpl.docx", docx,
                                     "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
            ok("管理员上传 DOCX 模板 200", resp.status_code == 200
               and resp.json()["meta"]["id"] == "classic_test"
               and resp.json()["meta"]["format"] == "docx", resp.text[:160])
            resp = admin.get("/api/admin/resume-templates")
            ok("管理员读模板列表不含 html",
               resp.status_code == 200 and "html" not in (resp.json()["templates"][0] or {}), resp.text[:160])
            resp = admin.post("/api/admin/resume-templates/upload",
                              data={"id": "bad_tpl", "name": "假文件", "enabled": "true"},
                              files={"file": ("bad.docx", b"NOT_A_ZIP", "application/octet-stream")})
            ok("管理员上传非 DOCX 模板 400",
               resp.status_code == 400 and resp.json()["error"] == "TEMPLATE_REJECTED", resp.text[:160])

        # 润色：PII 双向闸门 + 本地链路 + 诊断结构
        clean = {"target_role": "数据分析实习生", "summary": "熟悉 Python 与 SQL。",
                 "experiences": ["用 SQL 完成分组统计"], "skills": "Python, SQL"}
        ok("合法脱敏 payload 通过 PII 闸门", privacy.scan_pii(clean) == [], str(privacy.scan_pii(clean)))
        resp = personal.post("/api/resume-polish", json={**clean, "summary": "联系 13800138000"})
        ok("请求含手机号被拒 403", resp.status_code == 403 and resp.json()["error"] == "PII_BLOCKED",
           resp.text[:160])

        fake = {"polished": {"summary": "熟悉 Python。", "experiences": ["完成分组统计"], "skills": "SQL"},
                "diagnostics": [{"type": "no_evidence", "field": "experience[0]", "quote": "完成分组统计",
                                 "suggestion": "补一句统计口径", "actionable": True},
                                {"type": "capability_gap", "field": "skills", "quote": "SQL",
                                 "suggestion": "补学窗口函数", "actionable": False}],
                "note": "未改动你的事实与时间；只调整表达。"}
        with patch.object(local_vlm, "polish", return_value=fake):
            resp = personal.post("/api/resume-polish", json=clean)
        ok("本地润色返回诊断结构", resp.status_code == 200 and
           resp.json()["diagnostics"][0]["actionable"] is True and
           resp.json()["diagnostics"][1]["actionable"] is False, resp.text[:200])
        ok("本地润色声明不出机", resp.status_code == 200 and resp.json()["data_leaves_device"] is False)

        bad_out = {**fake, "polished": {**fake["polished"], "summary": "邮箱 a@b.com"}}
        with patch.object(local_vlm, "polish", return_value=bad_out):
            resp = personal.post("/api/resume-polish", json=clean)
        ok("输出含邮箱被拒 400",
           resp.status_code == 400 and resp.json()["error"] == "OUTPUT_CONTAINS_PERSONAL_DATA", resp.text[:160])

        bad_count = {**fake, "polished": {**fake["polished"], "experiences": []}}
        with patch.object(local_vlm, "polish", return_value=bad_count):
            resp = personal.post("/api/resume-polish", json=clean)
        ok("经历条数不一致被拒 400",
           resp.status_code == 400 and resp.json()["error"] == "POLISH_COUNT_MISMATCH", resp.text[:160])

        # 表达范式卡片只在内部匹配后注入用户提示；卡片备注不进模型。
        phrase_clean = {**clean, "experiences": ["负责数据看板，提升效率，交付指标"]}
        seen: dict[str, Any] = {}

        def _capture(payload):
            seen.update(payload)
            return fake

        with patch.object(local_vlm, "polish", side_effect=_capture):
            resp = personal.post("/api/resume-polish", json=phrase_clean)
        ok("范式骨架注入润色请求", "表达范式示范" in str(seen.get("phrase_examples") or ""),
           str(seen.get("phrase_examples") or "")[:120])
        ok("响应区分召回与采纳", resp.status_code == 200
           and isinstance(resp.json().get("recalled_cards"), list)
           and resp.json().get("applied_cards") == []
           and resp.json().get("applied_by") == {}
           and resp.json().get("phrases_used") == [], resp.text[:160])
        ok("卡片备注不送模型", "无基线数据不要补数字" not in str(seen.get("phrase_examples") or ""))

        # 事实串味：输出出现输入没有的专名 / 百分比 → 整批拒绝，保留诊断与原文，不生成快照。
        drifted = {**fake, "polished": {**fake["polished"],
                                     "summary": "熟悉 Python 与 Spark，效率提升 30%"}}
        drift_audits: list[tuple[Any, Any]] = []
        with patch.object(local_vlm, "polish", return_value=drifted), \
             patch.object(privacy, "audit", side_effect=lambda *a, **k: drift_audits.append((a, k))):
            resp = personal.post("/api/resume-polish", json=clean)
        body = resp.json()
        ok("事实串味返回 400 FACT_DRIFT",
           resp.status_code == 400 and body.get("error") == "FACT_DRIFT", resp.text[:160])
        ok("串味降级保留原文与诊断",
           body.get("polished", {}).get("summary") == clean["summary"]
           and body.get("diagnostics") == fake["diagnostics"], resp.text[:160])
        ok("串味提示明确不显示被拒文本",
           "已拦截" in (body.get("message") or "") and "Spark" not in resp.text, resp.text[:160])
        ok("串味审计不记字段与差集",
           not any("Spark" in str((a, k)) or "30%" in str((a, k)) for a, k in drift_audits),
           str(drift_audits)[:160])

    # 本地 4B 模型偶发合并 / 拆分经历，润色层必须确定性与输入对齐，不能让整次请求失败
    payload = {"summary": "原概述", "experiences": ["经历一", "经历二"], "skills": "SQL",
               "deep_layout": True}
    aligned = local_vlm._align_polish(
        {"polished": {"summary": "", "experiences": ["合并后的一条"], "skills": ""}}, payload)
    ok("模型合并经历时按已脱敏原文补齐",
       aligned["polished"]["experiences"] == ["合并后的一条", "经历二"], str(aligned))
    ok("模型留空字段时回退到原文",
       aligned["polished"]["summary"] == "原概述" and aligned["polished"]["skills"] == "SQL")
    aligned_more = local_vlm._align_polish(
        {"polished": {"experiences": ["一", "二", "三"]}}, {"experiences": ["原文一"]})
    ok("模型多拆经历时按输入条数截断且不缩水",
       aligned_more["polished"]["experiences"] == ["原文一"], str(aligned_more))
    long_source = "长" * 1000
    long_aligned = local_vlm._align_polish(
        {"polished": {"experiences": ["改写"] * 21}},
        {"experiences": [long_source] + ["经历%d" % i for i in range(20)]})
    ok("润色对齐沿用解析上限 1200 字 / 20 条",
       len(long_aligned["polished"]["experiences"]) == 20 and
       long_aligned["polished"]["experiences"][0] == long_source,
       str([len(x) for x in long_aligned["polished"]["experiences"]]))
    shrunk = local_vlm._align_polish(
        {"polished": {"summary": "熟悉 Python。",
                      "experiences": ["用 SQL 分组统计"],
                      "skills": "SQL"}},
        {"summary": "熟悉 Python 与 SQL，做过用户行为分析与报表。",
         "experiences": ["用 SQL 完成用户分组统计并输出多张周报，支撑运营决策"],
         "skills": "Python, SQL, Excel"})
    ok("事实丢失才回退（概述 / 技能）",
       shrunk["polished"]["summary"] == "熟悉 Python 与 SQL，做过用户行为分析与报表。" and
       shrunk["polished"]["skills"] == "Python、SQL、Excel", str(shrunk))
    ok("压缩超过 30% 即使英文令牌齐全也回退原文",
       shrunk["polished"]["experiences"][0] ==
       "用 SQL 完成用户分组统计并输出多张周报，支撑运营决策", str(shrunk))
    # 纯中文经历：同义改写保留动作类别可以过闸，删掉整类动作 / 结果必须回退。
    cn = local_vlm._align_polish(
        {"polished": {"experiences": ["负责后端接口开发"]}},
        {"experiences": ["负责后端接口开发，通过参数化查询防止注入，完成联调上线并交付验收"]})
    ok("中文动作与结果被删掉时回退原文",
       cn["polished"]["experiences"][0] ==
       "负责后端接口开发，通过参数化查询防止注入，完成联调上线并交付验收", str(cn))
    cn_same = local_vlm._align_polish(
        {"polished": {"experiences": ["主导后端接口开发，通过参数化查询防止注入，完成联调并交付验收"]}},
        {"experiences": ["负责后端接口开发，通过参数化查询防止注入，完成联调上线并交付验收"]})
    ok("中文同义改写不误伤",
       cn_same["polished"]["experiences"][0] !=
       "负责后端接口开发，通过参数化查询防止注入，完成联调上线并交付验收", str(cn_same))
    cn_short = local_vlm._align_polish(
        {"polished": {"experiences": ["负责接口开发，与测试同事沟通，完成迭代"]}},
        {"experiences": ["负责后端接口开发，与产品、测试同事保持日常沟通，按时完成每周迭代"]})
    ok("纯中文经历压缩超 30% 时回退原文",
       cn_short["polished"]["experiences"][0] ==
       "负责后端接口开发，与产品、测试同事保持日常沟通，按时完成每周迭代", str(cn_short))
    ok("压缩回退留下 compressed 告警",
       any(d.get("type") == "compressed" for d in cn_short.get("diagnostics") or []),
       str(cn_short.get("diagnostics")))
    lost_fact = local_vlm._align_polish(
        {"polished": {"experiences": ["完成分组统计"]}},
        {"experiences": ["使用 Python 完成用户分组统计"]})
    ok("技术名词丢失时仍回退原文",
       lost_fact["polished"]["experiences"][0] == "使用 Python 完成用户分组统计", str(lost_fact))
    line_calls: list[str] = []

    def _line_reply(messages, schema):
        line_calls.append(str(messages[0]["content"]))
        source = messages[1]["content"].split("原文：", 1)[1].splitlines()[0]
        return {"text": "改后" + source}

    with patch.object(local_vlm, "_invoke_model", side_effect=_line_reply):
        data = local_vlm.polish(payload)
    ok("本地逐条短 prompt 每条一次调用",
       len(line_calls) == 4 and all(t == local_vlm.POLISH_LINE_INSTRUCTION for t in line_calls),
       str(line_calls))
    ok("本地润色链路按原条数组装",
       len(data["polished"]["experiences"]) == 2 and
       data["polished"]["experiences"] == ["改后经历一", "改后经历二"] and
       data["polished"]["summary"] == "改后原概述", str(data))
    ok("逐条结果也生成编排计划",
       data["layout_plan"]["version"] == "layout_plan_v1" and
       [s["key"] for s in data["layout_plan"]["sections"]] == ["summary", "experiences", "skills"],
       str(data.get("layout_plan")))
    # 事实闸门分级：小写普通英文改写词不误拦，凭空大写专名 / 数字仍严拦。
    base = {"experiences": ["使用 Python 完成 library management 系统"]}
    ok("小写普通英文词改写不触发串味",
       not resume_router._fact_drift(base, {"experiences": ["使用 Python 完成 library management 系统，提升效率"]}))
    ok("凭空大写专名仍被串味闸门拦截",
       bool(resume_router._fact_drift(base, {"experiences": ["使用 Python 完成 library management 系统，获得 AWS 认证"]})))
    ok("凭空数字仍被串味闸门拦截",
       bool(resume_router._fact_drift(base, {"experiences": ["使用 Python 完成 library management 系统，效率提升 95%"]})))
    # 复合技术名 + 连接：Python+MySQL 与分写视作同一批事实，不再被判成凭空新增 / 丢失。
    plus_src = "负责图书馆管理系统开发，使用 Python 和 MySQL 完成借阅功能，提升了效率"
    plus_out = "主导开发，用 Python+MySQL 做了图书借阅系统，提高效率"
    ok("复合技术名不再被串味闸门误判",
       not resume_router._fact_drift({"experiences": [plus_src]}, {"experiences": [plus_out]}))
    ok("复合技术名不再被对齐闸门误判丢事实",
       not (local_vlm._fact_fingerprint(plus_src, soft=True) -
            local_vlm._fact_fingerprint(plus_out, soft=True)))
    ok("C++ 等语言名不被加号拆分",
       local_vlm._plus_split("C++") == ["C++"] and
       local_vlm._plus_split("Python+MySQL") == ["Python", "MySQL"])
    # 动作组不再当必须保留的事实：「管理系统」的「管理」是名词，不能因换说法判丢事实。
    ok("中文动作组不进真实性闸门",
       not (local_vlm._fact_fingerprint("负责管理系统开发", soft=True) -
            local_vlm._fact_fingerprint("主导借阅平台建设", soft=True)))
    ok("结果令牌缺失仍被真实性闸门拦截",
       bool(local_vlm._fact_fingerprint(plus_src, soft=True) -
            local_vlm._fact_fingerprint("主导开发，用 Python+MySQL 做了借阅系统", soft=True)))
    # 骨架命中豁免长度回退：0.67 的受控精简被采纳；无骨架时同样长度仍回退。
    phrase_payload = {"experiences": [plus_src], "summary": "", "skills": "",
                      "phrase_examples": ("表达范式示范：\n"
                                          "1. [技术栈落地] 使用〔技术栈〕实现〔功能〕，负责〔具体环节〕\n"
                                          "槽位只能填用户原文已有的信息。")}
    pat = local_vlm._line_patterns(phrase_payload["phrase_examples"])
    ok("骨架命中判定识别同义动作",
       len(pat) == 1 and local_vlm._skeleton_hit(plus_out, pat[0]))
    adopted = local_vlm._align_polish(
        {"polished": {"summary": "", "experiences": [plus_out], "skills": ""},
         "diagnostics": []}, phrase_payload)
    ok("命中骨架的受控精简被采纳",
       adopted["polished"]["experiences"][0] == plus_out, str(adopted["polished"]))
    terse = "主导开发，用 Python+MySQL 完成借阅，提升效率"  # 短于 70%，保留结果令牌，命中同一骨架
    ok("短样本确实触发长度阈值", len(terse) < len(plus_src) * 0.7 and
       local_vlm._skeleton_hit(terse, pat[0]))
    plain = local_vlm._align_polish(
        {"polished": {"summary": "", "experiences": [terse], "skills": ""},
         "diagnostics": []},
        {"experiences": [plus_src], "summary": "", "skills": ""})
    ok("无骨架时过度压缩仍回退",
       plain["polished"]["experiences"][0] == plus_src and
       any(d.get("type") == "compressed" for d in plain.get("diagnostics") or []))
    kept = local_vlm._align_polish(
        {"polished": {"summary": "", "experiences": [terse], "skills": ""},
         "diagnostics": []}, phrase_payload)
    ok("有骨架时同等压缩被采纳", kept["polished"]["experiences"][0] == terse,
       str(kept["polished"]))
    # 中文身份 / 范围词真实性：按语义对立组归一，跨组才算失真；同义改写不误伤。
    id_src = "担任班级学习委员，搭建师生沟通桥梁，助力班级学风建设。"
    scope_src = "独立开发的图书管理 Web 应用，全部参数化查询防注入"
    def _fingerprint_miss(src, out):
        return (local_vlm._fact_fingerprint(src, soft=True) -
                local_vlm._fact_fingerprint(out, soft=True))
    ok("独立→参与 被真实性闸门拦截",
       bool(_fingerprint_miss(scope_src, scope_src.replace("独立", "参与"))))
    ok("全部→部分 被真实性闸门拦截",
       bool(_fingerprint_miss(scope_src, scope_src.replace("全部", "部分"))))
    ok("职务被换掉 被真实性闸门拦截",
       bool(_fingerprint_miss(id_src, id_src.replace("学习委员", "文艺委员"))))
    ok("职务被抹掉 被真实性闸门拦截",
       bool(_fingerprint_miss(id_src, id_src.replace("担任班级学习委员", "基于班级管理机制"))))
    ok("同义范围词不误伤（全部→所有）",
       not _fingerprint_miss(scope_src, scope_src.replace("全部", "所有")))
    ok("同义范围词不误伤（独立→单独）",
       not _fingerprint_miss(scope_src, scope_src.replace("独立", "单独")))
    ok("职务简称不误伤（学习委员→学委）",
       not _fingerprint_miss(id_src, id_src.replace("学习委员", "学委")))
    ok("端到端：独立→参与 整条回退原文",
       local_vlm._align_polish(
           {"polished": {"summary": "", "experiences": [scope_src.replace("独立", "参与")],
                         "skills": ""}, "diagnostics": []},
           {"experiences": [scope_src], "summary": "", "skills": ""}
       )["polished"]["experiences"][0] == scope_src)
    ok("端到端：职务被换 整条回退原文",
       local_vlm._align_polish(
           {"polished": {"summary": "", "experiences": [id_src.replace("学习委员", "文艺委员")],
                         "skills": ""}, "diagnostics": []},
           {"experiences": [id_src], "summary": "", "skills": ""}
       )["polished"]["experiences"][0] == id_src)
    ok("串味闸门不纳入范围词（保住话术生效）",
       not resume_router._fact_drift(
           {"experiences": ["搭建了图书管理系统"]},
           {"experiences": ["搭建图书管理系统，覆盖借阅并负责接口设计"]}))
    with patch.object(phrase_cards, "enabled_cards",
                      return_value=[dict(c) for c in phrase_cards.BUILTIN_CARDS]):
        wide_hits = phrase_cards.match(
            ["ai应用开发工程师", "Python、SQL、Express、RAG",
             "图书管理系统：Express+MySQL，实现增删改查与分页查询，支撑运营决策"], limit=3)
    ok("目标岗位与技能参与范式匹配", len(wide_hits) >= 2,
       str([c["id"] for c in wide_hits]))
    vague = local_vlm._align_polish(
        {"polished": {"summary": "熟悉数据", "experiences": ["做了一些项目"], "skills": "SQL"},
         "diagnostics": []},
        {"summary": "做过一些数据项目", "experiences": ["做了一些项目"], "skills": "SQL"})
    ok("模糊措辞漏诊断时确定性补一条",
       len(vague.get("diagnostics") or []) == 1 and
       vague["diagnostics"][0]["type"] == "no_evidence", str(vague.get("diagnostics")))

    # 本地任务只走 local_vlm，不进 llm 的云端任务白名单
    ok("resume_polish 不在云端任务白名单", "resume_polish" not in server.llm.TASK_KINDS)
    ok("本地润色函数存在", callable(local_vlm.polish))
    short = local_vlm._build_line_messages("用 SQL 完成分组统计")
    ok("短 prompt 只有一句话和极简指令",
       len(short) == 2 and short[0]["content"] == local_vlm.POLISH_LINE_INSTRUCTION and
       short[1]["content"] == "原文：用 SQL 完成分组统计", str(short))
    ok("短 prompt 不再塞 JSON 契约与编排规则",
       not any(k in str(short) for k in ("layout_plan", "diagnostics", "polished")))
    ok("逐条输出 schema 只有 text 字段", set(local_vlm.PolishLine.model_fields) == {"text"})
    ok("长润色提示词已删除", not hasattr(local_vlm, "POLISH_SYSTEM") and
       not hasattr(local_vlm, "LAYOUT_PLAN_HINT"))
    patterns = local_vlm._line_patterns(
        "表达范式示范（仅参考句式与节奏）：\n1. [技能应用] 使用〔技术栈〕实现〔功能〕\n槽位只能填用户原文已有的信息")
    ok("范式只取骨架句子不取规则", patterns == ["使用〔技术栈〕实现〔功能〕"], str(patterns))
    ok("诊断类型由代码闸门固定",
       all(d["type"] in ("no_evidence", "no_quant", "unclear", "capability_gap")
           for d in vague["diagnostics"]), str(vague["diagnostics"]))

    # 方案 A：删掉脱敏-还原链路，画像 / 润色 / 导出三处一致用真名。
    ok("ResumeExtract schema 已删 org_names", "org_names" not in local_vlm.ResumeExtract.model_fields)
    ok("提示词要求单位照抄真名、删掉强制脱敏规则",
       "单位名一律照抄原文真名" in local_vlm.RESUME_EXTRACT_SYSTEM
       and "一律禁止出现真实学校名" not in local_vlm.RESUME_EXTRACT_SYSTEM
       and "org_names" not in local_vlm.RESUME_EXTRACT_SYSTEM)
    ok("字段清单已删 org_names", "org_names" not in local_vlm._build_messages(
        "resume_extract_text", {"resume_text": "测试文本" * 20})[1]["content"])
    ok("coerce_org_names 已删除", not hasattr(local_vlm, "coerce_org_names"))
    # 真名贯穿画像：不脱敏、不被 PII 闸门误拦（scan_pii 只管手机号/身份证/邮箱）。
    real_model = {"experience_context": ["洛阳理工学院：担任学习委员，组织学风建设",
                                         "某某科技有限公司：负责后端开发"],
                  "education": "本科", "skills": ["Python"]}
    coarse = local_vlm.coerce_profile(real_model)
    all_exp = " ".join(str(x) for x in (coarse.get("experience_context") or []) +
                       (coarse.get("project_context") or []))
    ok("画像保留真实单位名", "洛阳理工学院" in all_exp and "某某科技有限公司" in all_exp, all_exp)
    ok("画像不再出现某单位/某学校占位", "某单位" not in all_exp and "某学校" not in all_exp, all_exp)

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
