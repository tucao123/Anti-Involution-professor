#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简历润色单测：模板白名单 / 管理员鉴权 / PII 双向闸门 / 本地链路 / 诊断结构。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth
import local_vlm
import privacy
import resume_templates as rt
import server
from fastapi.testclient import TestClient

PASS = 0
FAIL = 0
HTML = ('<html><head><style>body{font-family:sans-serif}</style></head><body>'
        '<h1>{{name}} · {{target_role}}</h1><p>{{summary}}</p><div>{{experiences}}</div>'
        '<div>{{skills}}</div></body></html>')
META = {"id": "classic_test", "name": "测试模板", "description": "单页",
        "slots": ["name", "target_role", "summary", "experiences", "skills"], "enabled": True}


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
    meta = rt.save(META, HTML)
    ok("模板保存与元信息", meta["id"] == "classic_test" and len(rt.list_enabled()) == 1)
    ok("同名 id 更新而非重复", rt.save({**META, "name": "改名"}, HTML)["name"] == "改名"
       and len(rt.list_all()) == 1)
    for label, bad in (("脚本注入", "<script>alert(1)</script>" + HTML),
                       ("事件属性", HTML.replace("<body>", '<body onclick="x()">')),
                       ("外链资源", HTML.replace("</head>", '<img src="https://x.cn/a.png"></head>')),
                       ("未知占位符", HTML.replace("{{summary}}", "{{secret}}"))):
        try:
            rt.save({**META, "id": "bad_tpl"}, bad)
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
    write_paths = ["/api/admin/resume-templates", "/api/admin/resume-templates/delete",
                   "/api/admin/resume-templates/toggle"]
    with patch.object(auth, "mode", return_value="required"):
        anon = TestClient(server.app)
        for path in write_paths:
            resp = anon.post(path, json={})
            ok("匿名写管理模板 401 " + path.rsplit("/", 1)[-1],
               resp.status_code == 401 and resp.json().get("error") == "AUTH_REQUIRED",
               str(resp.status_code))
        resp = anon.get("/api/admin/resume-templates")
        ok("匿名读模板源码 403", resp.status_code == 403 and resp.json().get("error") == "ADMIN_REQUIRED",
           str(resp.status_code))

        personal = TestClient(server.app)
        st = personal.post("/api/auth/wechat/authorize", json={}).json()["state"]
        personal.post("/api/auth/wechat/demo/confirm", json={"state": st})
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
            resp = admin.post("/api/admin/resume-templates", json={**META, "html": HTML})
            ok("管理员保存模板 200", resp.status_code == 200 and resp.json()["meta"]["id"] == "classic_test",
               resp.text[:160])
            resp = admin.get("/api/admin/resume-templates")
            ok("管理员读模板源码含 html",
               resp.status_code == 200 and "html" in (resp.json()["templates"][0] or {}), resp.text[:160])
            resp = admin.post("/api/admin/resume-templates", json={**META, "html": "<script>x</script>" + HTML})
            ok("管理员提交 XSS 模板 400",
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

    # 本地任务只走 local_vlm，不进 llm 的云端任务白名单
    ok("resume_polish 不在云端任务白名单", "resume_polish" not in server.llm.TASK_KINDS)
    ok("本地润色函数存在", callable(local_vlm.polish))
    ok("提示词要求模糊措辞必须诊断", "diagnostics 就必须至少给 1 项" in local_vlm.POLISH_SYSTEM
       and "不能返回空数组" in local_vlm._build_polish_messages(clean)[1]["content"])
    try:
        local_vlm.PolishOutput.model_validate({
            "polished": {"summary": "x"},
            "diagnostics": [{"type": "unknown", "field": "skills", "suggestion": "改一下", "actionable": True}],
            "note": "x"})
        ok("非法诊断 type 被 schema 拒绝", False)
    except Exception:
        ok("非法诊断 type 被 schema 拒绝", True)

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
