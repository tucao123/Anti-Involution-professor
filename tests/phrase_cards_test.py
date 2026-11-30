#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""表达范式卡片回归：源头无事实闸门 / 默认集 / tags 匹配 / 管理接口鉴权。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import auth  # noqa: E402
import phrase_cards as pc  # noqa: E402
import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def main():
    old_root = pc.ROOT
    pc.ROOT = Path(tempfile.mkdtemp(prefix="zhiyin-phrases-"))
    try:
        defaults = pc.cards()
        ok("内置卡默认可用", len(defaults) >= 8 and all(c["builtin"] for c in defaults),
           str(len(defaults)))
        ok("四类内置卡齐备", set(c["type"] for c in defaults) == set(pc.TYPES))
        ok("内置骨架无数字英文专名",
           all(not pc._BAD_FACT.search(c["pattern"]) for c in defaults))
        ok("内置卡带槽位", all("〔" in c["pattern"] and "〕" in c["pattern"] for c in defaults))

        rejects = [
            ("数字", {"id": "bad_1", "type": "quant_result", "tags": ["成果"],
                     "pattern": "提升效率 30%"}),
            ("年份", {"id": "bad_2", "type": "quant_result", "tags": ["成果"],
                     "pattern": "在 2024 年完成〔任务〕"}),
            ("英文专名", {"id": "bad_3", "type": "skill_application", "tags": ["技术栈"],
                      "pattern": "使用 Python 实现〔功能〕"}),
            ("引号实体", {"id": "bad_4", "type": "responsibility", "tags": ["交付"],
                      "pattern": '交付「某项目」的〔产出〕'}),
            ("机构词", {"id": "bad_5", "type": "responsibility", "tags": ["交付"],
                     "pattern": "协同〔公司〕交付〔产出〕"}),
            ("无槽位", {"id": "bad_6", "type": "responsibility", "tags": ["交付"],
                     "pattern": "完成交付与沉淀"}),
            ("超长", {"id": "bad_7", "type": "responsibility", "tags": ["交付"],
                     "pattern": "交付〔产出〕" + "很" * 200}),
            ("中文业务词", {"id": "bad_8", "type": "skill_application", "tags": ["技术栈"],
                       "pattern": "基于企业级知识库实现多租户文档智能检索与〔功能〕"}),
            ("业务词当槽位", {"id": "bad_9", "type": "skill_application", "tags": ["技术栈"],
                         "pattern": "使用〔企业级知识库〕实现〔功能〕"}),
            ("业务词标签", {"id": "bad_10", "type": "skill_application", "tags": ["企业级"],
                        "pattern": "使用〔技术栈〕实现〔功能〕"}),
        ]
        for label, payload in rejects:
            try:
                pc.save_card(payload)
                ok("闸门拒绝" + label, False, "被接受")
            except pc.CardRejected:
                ok("闸门拒绝" + label, True)

        good = {"id": "my_quant_01", "type": "quant_result", "tags": ["成果", "提升", "指标"],
                "pattern": "梳理〔流程〕并改进〔指标〕，交付〔结果〕", "note": "仅提示，不送模型"}
        saved = pc.save_card(good)
        ok("自定义卡入库", saved["id"] == "my_quant_01" and len(pc.cards()) == len(defaults) + 1)
        pc.save_card({**good, "pattern": "优化〔流程〕，改善〔指标〕并交付〔结果〕"})
        ok("同 id 更新而非重复", len(pc.cards()) == len(defaults) + 1)
        try:
            pc.save_card({**good, "id": "builtin_quant_01"})
            ok("内置卡不可编辑", False)
        except pc.CardRejected:
            ok("内置卡不可编辑", True)

        ok("内置卡可停用", pc.toggle("builtin_quant_01", False)["enabled"] is False
           and next(c for c in pc.cards() if c["id"] == "builtin_quant_01")["enabled"] is False)
        pc.toggle("builtin_quant_01", True)
        ok("自定义卡可删除", pc.delete("my_quant_01") and not pc.delete("builtin_quant_01"))

        hits = pc.match(["梳理报表流程，提升查询效率，交付指标看板", "使用技术栈搭建功能"], limit=4)
        ok("tags 匹配有命中", bool(hits), str(hits))
        ok("每类最多两张且总数不超四", len(hits) <= 4 and all(
            sum(1 for c in hits if c["type"] == t) <= 2 for t in pc.TYPES), str(hits))
        ok("无命中返回空", pc.match([]) == [] and pc.match(["今天天气很好"]) == [])
        demo = pc.format_examples(hits[:2])
        ok("示范段只含骨架不含备注", "〔" in demo and "仅提示" not in demo and "不是事实来源" in demo)

        abstracted = pc.extract_from_text(
            "基于企业级知识库支持多租户文档智能检索，覆盖文档上传、切片向量化与语义检索等环节，交付可核对的结果")
        ok("中文业务词抽成槽位", bool(abstracted) and all(
            not any(w in c["pattern"] for w in ("企业级", "多租户", "文档", "语义检索"))
            for c in abstracted), str([c["pattern"] for c in abstracted]))

        admin_hash = auth.make_admin_hash("StrongPass2026")
        with patch.object(auth, "mode", return_value="required"):
            anon = TestClient(server.app)
            r = anon.get("/api/admin/phrase-cards")
            ok("匿名读卡片 403", r.status_code == 403 and r.json().get("error") == "ADMIN_REQUIRED",
               str(r.status_code))
            for path in ("/api/admin/phrase-cards", "/api/admin/phrase-cards/toggle",
                         "/api/admin/phrase-cards/delete"):
                r = anon.post(path, json={})
                ok("匿名写卡片 401 " + path.rsplit("/", 1)[-1],
                   r.status_code == 401 and r.json().get("error") == "AUTH_REQUIRED",
                   str(r.status_code))

            personal = TestClient(server.app)
            st = personal.post("/api/auth/wechat/authorize", json={}).json()["state"]
            personal.post("/api/auth/wechat/demo/confirm", json={"state": st})
            r = personal.post("/api/admin/phrase-cards", json=good)
            ok("个人写卡片 403", r.status_code == 403 and r.json().get("error") == "FORBIDDEN",
               str(r.status_code))

            def _secret(key):
                return admin_hash if key == "ADMIN_PASSWORD_HASH" else None

            with patch("auth.secure_config.secret", side_effect=_secret):
                admin = TestClient(server.app)
                lg = admin.post("/api/auth/admin/login", json={"password": "StrongPass2026"})
                ok("管理员登录", lg.status_code == 200 and lg.json()["role"] == "admin")
                r = admin.get("/api/admin/phrase-cards")
                ok("管理员读卡片 200", r.status_code == 200 and len(r.json()["cards"]) >= 8,
                   str(r.status_code))
                r = admin.post("/api/admin/phrase-cards", json=good)
                ok("管理员写卡片 200", r.status_code == 200 and r.json()["card"]["id"] == good["id"],
                   r.text[:160])
                r = admin.post("/api/admin/phrase-cards", json=rejects[0][1])
                ok("管理接口拒绝带数字骨架", r.status_code == 400
                   and r.json().get("error") == "CARD_REJECTED", r.text[:160])
                r = admin.post("/api/admin/phrase-cards/toggle",
                               json={"id": good["id"], "enabled": False})
                ok("管理员停用卡片 200", r.status_code == 200 and r.json()["card"]["enabled"] is False)
                r = admin.post("/api/admin/phrase-cards/delete", json={"id": good["id"]})
                ok("管理员删除卡片 200", r.status_code == 200 and r.json()["deleted"] == good["id"])
    finally:
        pc.ROOT = old_root

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
