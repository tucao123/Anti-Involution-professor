#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""找回密码回归：一次性令牌 / 防枚举 / 过期 / 重置后旧密码失效。

用临时文件隔离账号库与令牌库，mock 掉 SMTP 发信（不发真实邮件）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import local_accounts as la
import auth

PASS = 0
FAIL = 0


def check(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1; print("  PASS", name)
    else:
        FAIL += 1; print("  FAIL", name)


print("=== 找回密码回归 ===")

# 隔离：文件后端 + 临时账号库 + 临时令牌库
os.environ["AUTH_ACCOUNTS_BACKEND"] = "file"
_d = Path(tempfile.mkdtemp(prefix="zy_reset_"))
la.STORE_FILE = _d / "accounts.json"
la._FAILS.clear()

import password_reset as pr
pr.FALLBACK_FILE = _d / "resets.json"

# mock 配置：SMTP 已配置
def _cfg_get(key, default=None):
    return {
        "SMTP_HOST": "smtp.example.com", "SMTP_USER": "noreply@example.com",
        "SMTP_FROM_NAME": "职引者", "APP_BASE_URL": "http://example.com",
    }.get(key, default)

def _cfg_int(key, default):
    return default

# mock 发信：捕获 token
captured = {}
def _fake_send(to, token):
    captured["to"] = to
    captured["token"] = token

# 注册一个邮箱账号
reg = la.register("finder@example.com", "OldPass1234", "找回测试")
check(reg["role"] == auth.ROLE_PERSONAL, "邮箱账号注册成功")

with patch.object(pr.cfg, "get", side_effect=_cfg_get), \
     patch.object(pr.cfg, "integer", side_effect=_cfg_int), \
     patch("password_reset.secure_config.secret", side_effect=lambda k: "apppass" if k == "SMTP_PASS" else None), \
     patch.object(pr, "_send_mail", side_effect=_fake_send):
    # 1. 命中邮箱 → 发信
    r = pr.request_reset("finder@example.com")
    check(r["ok"] and r["sent"] is True, "命中邮箱账号返回 sent=True")
    check(captured.get("to") == "finder@example.com" and len(captured.get("token", "")) >= 20,
          "捕获到发往该邮箱的令牌")
    token = captured["token"]

    # 2. 不存在的账号 → 防枚举（ok 但 sent=False，不暴露存在性）
    r2 = pr.request_reset("nobody@example.com")
    check(r2["ok"] and r2["sent"] is False, "不存在的账号返回同样 ok（防枚举）")

    # 3. 用户名账号（非邮箱）→ 不自助发信
    la.register("plainuser", "PlainPass123", "用户名用户")
    r3 = pr.request_reset("plainuser")
    check(r3["ok"] and r3["sent"] is False, "用户名账号不自助发信")

    # 4. 令牌落库只有哈希，不含原文
    raw_db = pr.FALLBACK_FILE.read_text(encoding="utf-8") if pr.FALLBACK_FILE.exists() else ""
    check(token not in raw_db and pr._token_hash(token) in raw_db, "令牌库只存哈希不存原文")

    # 5. 用令牌重置密码
    r4 = pr.confirm_reset(token, "NewPass5678")
    check(r4["ok"], "令牌重置密码成功")
    check(la.login("finder@example.com", "NewPass5678")["sub"] == reg["sub"],
          "新密码可登录")
    try:
        la.login("finder@example.com", "OldPass1234")
        check(False, "旧密码已失效")
    except la.AccountError:
        check(True, "旧密码已失效")

    # 6. 令牌一次性：重放被拒
    try:
        pr.confirm_reset(token, "Another1234")
        check(False, "令牌一次性（重放被拒）")
    except pr.ResetError as e:
        check(e.code == "TOKEN_EXPIRED", "令牌一次性（重放被拒）")

    # 7. 过期令牌被拒
    exp_token = "expired_token_value_123456"
    data = pr._load_all()
    data[pr._token_hash(exp_token)] = {"slot": la._slot("finder@example.com"),
                                       "exp": int(time.time()) - 1, "created_at": pr._now()}
    pr._save_all(data)
    try:
        pr.confirm_reset(exp_token, "Whatever1234")
        check(False, "过期令牌被拒")
    except pr.ResetError as e:
        check(e.code == "TOKEN_EXPIRED", "过期令牌被拒")

    # 8. 重置撤销该账号其他未用令牌
    r5 = pr.request_reset("finder@example.com")
    token2 = captured["token"]
    check(r5["sent"] and token2 != token, "再次发起得到新令牌")
    pr.confirm_reset(token2, "ThirdPass123")
    check(len(pr._load_all()) == 0, "重置后该账号所有令牌被清空")

# 9. 未配置 SMTP 时明确报错
with patch.object(pr.cfg, "get", side_effect=lambda k, d=None: "" if k == "SMTP_HOST" else d), \
     patch("password_reset.secure_config.secret", side_effect=lambda k: None):
    try:
        pr.request_reset("finder@example.com")
        check(False, "未配置 SMTP 时返回错误")
    except pr.ResetError as e:
        check(e.code == "EMAIL_NOT_CONFIGURED", "未配置 SMTP 时返回 EMAIL_NOT_CONFIGURED")

print("\n%d PASS / %d FAIL" % (PASS, FAIL))
raise SystemExit(0 if FAIL == 0 else 1)
