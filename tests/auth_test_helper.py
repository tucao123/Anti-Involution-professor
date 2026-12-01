#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试辅助：把账号库隔离到临时文件，并提供「正式注册即登录」拿 personal 会话。

背景：演示扫码（微信/GitHub demo confirm）已在正式化改造中退役，
所有只想拿一个 personal 身份的业务回归测试，统一改走正式的账号密码注册端点。
账号库隔离到进程私有临时文件，绝不污染真实 .privacy/accounts.json。
"""
from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_PASSWORD = "TestPass2026!"


def isolate_accounts() -> Path:
    """把本地账号库指向进程私有临时文件，并锁定 file 后端。返回临时文件路径。

    必须在 import server / 创建 TestClient 之前调用，确保进程内所有模块
    共享同一份被隔离的账号库。重复调用幂等（同一进程复用同一文件）。
    """
    import local_accounts as la
    # 显式锁定文件后端，避免本地 5432 恰好开着时误写 Postgres
    os.environ["AUTH_ACCOUNTS_BACKEND"] = "file"
    p = Path(tempfile.gettempdir()) / ("zy_test_accounts_%d.json" % os.getpid())
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    la.STORE_FILE = p
    la._FAILS.clear()
    return p


def register_session(client, tag: str = "tester", name: str = "测试用户"):
    """通过正式注册端点拿到 personal 会话（cookie 自动写入 client）。

    自动隔离账号库（幂等），返回注册响应，调用方可断言 status_code == 200 /
    role == personal。每次用唯一标识，避免同进程多 client 互相注册冲突。
    """
    isolate_accounts()
    identifier = "%s_%s" % (tag, uuid.uuid4().hex[:10])
    return client.post("/api/auth/register", json={
        "identifier": identifier, "password": DEFAULT_PASSWORD, "name": name,
    })
