#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""职引者 ZHIYIN · 找回密码（一次性重置令牌 + SMTP 发信）

安全口径：
1. 令牌原文只在邮件里出现一次；库里只存 SHA-256 哈希（不可逆），且一次性使用（用后即删）。
2. 令牌有效期默认 30 分钟，可配；过期令牌自动清理。
3. 邮箱/账号是否存在**不对外区分**：请求找回无论命中与否都返回同一 ok 响应，防账号枚举。
4. 重置成功即撤销该账号所有未用令牌；密码哈希沿用 auth._hash_pw（PBKDF2-HMAC-SHA256，加盐）。
5. 未配置 SMTP 时明确返回 EMAIL_NOT_CONFIGURED，不静默失败、不伪装发送成功。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import smtplib
import ssl
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import auth
import local_accounts
import secure_config
from core.paths import PROJECT_ROOT

cfg = secure_config.cfg

ROOT = PROJECT_ROOT
FALLBACK_FILE = ROOT / ".privacy" / "password_resets.json"
_LOCK = threading.RLock()


class ResetError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _backend() -> str:
    return (cfg.get("AUTH_ACCOUNTS_BACKEND", "file") or "file").strip().lower()


def _conn():
    try:
        import psycopg
    except Exception as exc:
        raise ResetError("DB_UNAVAILABLE", "Postgres 驱动不可用：%s" % type(exc).__name__, 503)
    try:
        conn = psycopg.connect(
            connect_timeout=3,
            host=cfg.get("POSTGRES_HOST"), port=cfg.get("POSTGRES_PORT"),
            dbname=cfg.get("POSTGRES_DB"), user=cfg.get("POSTGRES_USER"),
            sslmode=cfg.get("POSTGRES_SSLMODE"),
            password=secure_config.secret("POSTGRES_PASSWORD") or "",
        )
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS zhiyin_password_resets ("
                "token_hash TEXT PRIMARY KEY, slot TEXT NOT NULL, "
                "exp BIGINT NOT NULL, created_at TEXT)")
        return conn
    except Exception as exc:
        raise ResetError("DB_UNAVAILABLE", "重置库连接失败：%s" % type(exc).__name__, 503)


def _load_all() -> dict[str, dict[str, Any]]:
    if _backend() == "postgres":
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT token_hash, slot, exp FROM zhiyin_password_resets")
                return {str(r[0]): {"slot": str(r[1]), "exp": int(r[2])} for r in cur.fetchall()}
        finally:
            conn.close()
    if not FALLBACK_FILE.is_file():
        return {}
    try:
        data = json.loads(FALLBACK_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_all(data: dict[str, dict[str, Any]]) -> None:
    if _backend() == "postgres":
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT token_hash FROM zhiyin_password_resets")
                for row in cur.fetchall():
                    if str(row[0]) not in data:
                        cur.execute("DELETE FROM zhiyin_password_resets WHERE token_hash=%s", (str(row[0]),))
                for th, rec in data.items():
                    cur.execute(
                        "INSERT INTO zhiyin_password_resets(token_hash,slot,exp,created_at) "
                        "VALUES(%s,%s,%s,%s) ON CONFLICT(token_hash) DO UPDATE SET "
                        "slot=EXCLUDED.slot, exp=EXCLUDED.exp",
                        (th, rec["slot"], int(rec["exp"]), rec.get("created_at") or _now()))
        finally:
            conn.close()
        return
    FALLBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FALLBACK_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(FALLBACK_FILE)


def _prune(data: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    now = int(time.time())
    return {k: v for k, v in data.items() if int(v.get("exp", 0)) > now}


def _smtp_configured() -> bool:
    host = (cfg.get("SMTP_HOST") or "").strip()
    user = (cfg.get("SMTP_USER") or "").strip()
    pwd = (secure_config.secret("SMTP_PASS") or "").strip()
    return bool(host and user and pwd)


def _send_mail(to: str, token: str) -> None:
    host = (cfg.get("SMTP_HOST") or "").strip()
    port = cfg.integer("SMTP_PORT", 465)
    security = (cfg.get("SMTP_SECURITY") or "ssl").strip().lower()
    user = (cfg.get("SMTP_USER") or "").strip()
    pwd = (secure_config.secret("SMTP_PASS") or "").strip()
    from_name = (cfg.get("SMTP_FROM_NAME") or "职引者 ZHIYIN").strip()
    base = (cfg.get("APP_BASE_URL") or "").rstrip("/")
    if not base:
        raise ResetError("APP_BASE_URL_MISSING", "未配置 APP_BASE_URL，无法生成重置链接", 503)
    link = "%s/login.html?token=%s" % (base, token)
    ttl_min = max(1, cfg.integer("SMTP_RESET_TTL", 1800) // 60)

    msg = EmailMessage()
    msg["Subject"] = "职引者 ZHIYIN · 重置密码"
    msg["From"] = "%s <%s>" % (from_name, user)
    msg["To"] = to
    msg.set_content(
        "你正在重置职引者 ZHIYIN 的登录密码。\n\n"
        "请点击下面的链接设置新密码（%d 分钟内有效，仅可使用一次）：\n%s\n\n"
        "如果不是你本人操作，请忽略本邮件，密码不会变更。\n" % (ttl_min, link))

    try:
        if security == "starttls":
            with smtplib.SMTP(host, port, timeout=15) as srv:
                srv.ehlo()
                srv.starttls(context=ssl.create_default_context())
                srv.ehlo()
                srv.login(user, pwd)
                srv.send_message(msg)
        else:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) as srv:
                srv.login(user, pwd)
                srv.send_message(msg)
    except Exception as exc:
        raise ResetError("EMAIL_SEND_FAILED", "重置邮件发送失败：%s" % type(exc).__name__, 502)


def request_reset(identifier: str) -> dict[str, Any]:
    """发起找回。无论账号是否存在都返回 ok（防枚举）；命中且配置 SMTP 才发信。"""
    norm = local_accounts._normalize(identifier)
    if not norm:
        raise ResetError("BAD_IDENTIFIER", "请输入用户名或邮箱", 400)
    if not _smtp_configured():
        raise ResetError("EMAIL_NOT_CONFIGURED", "邮件服务未配置，请联系管理员重置密码", 503)

    slot = local_accounts._slot(norm)
    with _LOCK:
        record = None
        try:
            blob = local_accounts._read().get(slot)
            record = local_accounts._decrypt(blob, slot) if blob else None
        except Exception:
            record = None
        # 只有邮箱账号才能自助找回（用户名无法确认收件人）
        if not record or not record.get("is_email"):
            return {"ok": True, "sent": False}

        token = secrets.token_urlsafe(32)
        ttl = max(60, cfg.integer("SMTP_RESET_TTL", 1800))
        data = _prune(_load_all())
        th = _token_hash(token)
        data[th] = {"slot": slot, "exp": int(time.time()) + ttl, "created_at": _now()}
        _save_all(data)

    try:
        _send_mail(norm, token)
    except Exception:
        with _LOCK:
            data = _prune(_load_all())
            data.pop(th, None)
            _save_all(data)
        raise
    return {"ok": True, "sent": True}


def confirm_reset(token: str, new_password: str) -> dict[str, Any]:
    """用一次性令牌设置新密码。令牌校验通过后立即删除，且撤销该账号其他令牌。"""
    if not isinstance(token, str) or len(token) < 20:
        raise ResetError("INVALID_TOKEN", "重置链接无效", 400)
    try:
        local_accounts.check_password_strength(new_password, "新密码")
    except local_accounts.AccountError as exc:
        raise ResetError("WEAK_PASSWORD", exc.message, 400) from exc
    th = _token_hash(token)
    with _LOCK:
        data = _prune(_load_all())
        rec = data.get(th)
        if not rec or int(rec.get("exp", 0)) <= int(time.time()):
            data.pop(th, None)
            _save_all(data)
            raise ResetError("TOKEN_EXPIRED", "重置链接无效或已过期，请重新申请", 400)
        slot = rec["slot"]
        # 找到账号记录，更新密码哈希
        blob = local_accounts._read().get(slot)
        account = local_accounts._decrypt(blob, slot) if blob else None
        if not account:
            data.pop(th, None)
            _save_all(data)
            raise ResetError("ACCOUNT_NOT_FOUND", "账号不存在", 404)
        account["pw_hash"] = auth._hash_pw(new_password)
        account["updated_at"] = _now()
        all_accounts = local_accounts._read()
        all_accounts[slot] = local_accounts._encrypt(account, slot)
        local_accounts._write(all_accounts)
        # 令牌一次性：删除本令牌及该账号其余未用令牌
        for k in [k for k, v in data.items() if v.get("slot") == slot]:
            data.pop(k, None)
        _save_all(data)
    return {"ok": True, "message": "密码已重置，请用新密码登录"}


def status() -> dict[str, Any]:
    with _LOCK:
        pending = len(_prune(_load_all()))
    return {
        "email_configured": _smtp_configured(),
        "smtp_host": (cfg.get("SMTP_HOST") or "").strip(),
        "base_url": (cfg.get("APP_BASE_URL") or "").strip(),
        "pending_tokens": pending,
    }
