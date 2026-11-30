#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实模型耗时 SLO 硬断言（首次润色 / 洞察上下文 / 面试报告）。

与 fullflow_e2e.py 的 mock 基线不同：本用例通过 HTTP 打正在运行的服务，
真调 Ollama 与 qwen，超时即 FAIL，不把「冷启动 60s」当成可接受的通过。

依赖不齐（服务或模型没起）时输出 `SKIP PERF ...` 并退出 0，由 run_all.py 记为 SKIP；
设 ZHIYIN_REAL_SLO_REQUIRED=1 后依赖不齐也算 FAIL，适合有模型的 CI。

可用环境变量覆盖阈值：
    ZHIYIN_SLO_POLISH_FIRST=15  ZHIYIN_SLO_POLISH_WARM=8
    ZHIYIN_SLO_INSIGHT_FIRST=30 ZHIYIN_SLO_INSIGHT_WARM=15
    ZHIYIN_SLO_REPORT_MEDIAN=50 ZHIYIN_SLO_REPORT_WORST=55
报告走 qwen-plus，实测单次 8~45s、且会随云端负载持续上漂。硬阈值取「不可用线」
（中位数 50s / 最坏 55s），确保 61s 级回归必 FAIL；清单里的 15s 作为目标值打印 NOTE，
不因当天云端抖动把整条 CI 染红。目标硬断言可用环境变量按需收紧。
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import random
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "out"
BASE = os.environ.get("ZHIYIN_BASE_URL", "http://127.0.0.1:8848").rstrip("/")
REQUIRED = os.environ.get("ZHIYIN_REAL_SLO_REQUIRED", "") in ("1", "true", "yes")
OPENER = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def threshold(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


SLO = {
    "polish_first": threshold("ZHIYIN_SLO_POLISH_FIRST", 15.0),
    "polish_warm": threshold("ZHIYIN_SLO_POLISH_WARM", 8.0),
    "insight_first": threshold("ZHIYIN_SLO_INSIGHT_FIRST", 30.0),
    "insight_warm": threshold("ZHIYIN_SLO_INSIGHT_WARM", 15.0),
    "report_median": threshold("ZHIYIN_SLO_REPORT_MEDIAN", 50.0),
    "report_worst": threshold("ZHIYIN_SLO_REPORT_WORST", 55.0),
}
TIMINGS: dict[str, float] = {}
PASS = FAIL = 0

ROLE = "后端开发工程师"
PROJECT = "课程签到系统：使用 Python 与 MySQL 开发后端接口，完成数据表设计与联调。"
POLISH = {
    "target_role": ROLE,
    "summary": "熟悉 Python 与 SQL，做过后端接口项目。",
    "experiences": ["负责后端接口开发，使用 Python 完成联调"],
    "skills": "Python、SQL、FastAPI", "selected": [], "deep_layout": True,
    "model_mode": "local",
}
INSIGHT_CTX = {
    "target_role": ROLE, "skills": ["Python", "SQL", "FastAPI"],
    "experience": PROJECT, "jds": [], "top_k": 4,
}
REPORT = {
    "task": "report",
    "payload": {"role": ROLE, "project": PROJECT, "turns": 1, "mode": "standard",
                "gaps": ["补学 SQL"], "materials": [], "qa": []},
}


def ok(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS " + label)
    else:
        FAIL += 1
        print("FAIL " + label + ("  -> " + detail if detail else ""))


def slo(label: str, seconds: float, limit: float, target: float | None = None) -> None:
    """limit 是硬断言（超时 FAIL）；target 是清单目标，仅供可见性提示。"""
    ok("%s %.2fs <= SLO %.1fs" % (label, seconds, limit),
       seconds <= limit, "实测 %.2fs，阈值 %.1fs" % (seconds, limit))
    if target is not None and seconds > target:
        print("NOTE %s 高于目标 %.1fs（硬阈值 %.1fs 内，不计 FAIL）" %
              (label, target, limit))


def get(path: str, timeout: int = 10) -> tuple[int, dict]:
    with OPENER.open(BASE + path, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8", errors="ignore"))


def post(path: str, body: dict, timeout: int = 180) -> tuple[int, dict, float]:
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    started = time.perf_counter()
    with OPENER.open(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", errors="ignore"))
    return r.status, data, round(time.perf_counter() - started, 3)


def dependencies() -> tuple[str, dict]:
    """返回 (不可达原因, 状态快照)；空串表示依赖齐全。"""
    snapshot: dict = {}
    try:
        health, _ = get("/api/health", timeout=5)
        if health != 200:
            return "BFF /api/health=%d" % health, snapshot
    except Exception as exc:
        return "BFF 不可达：%s" % type(exc).__name__, snapshot
    try:
        _, snapshot = get("/api/local-vlm/status", timeout=6)
    except Exception as exc:
        return "本机模型状态不可达：%s" % type(exc).__name__, snapshot
    if not snapshot.get("ready"):
        return "本机模型未就绪（%s）" % snapshot.get("reason", ""), snapshot
    try:
        _, llm_status = get("/api/llm/status", timeout=6)
    except Exception as exc:
        return "qwen 状态不可达：%s" % type(exc).__name__, snapshot
    if not llm_status.get("configured"):
        return "服务端 qwen 未启用，面试报告无法真调", snapshot
    return "", snapshot


def wait_prewarm(status_snapshot: dict) -> dict:
    """预热是后台线程；启动后可能仍在加载权重，最多等 150s。"""
    info = dict(status_snapshot.get("prewarm") or {})
    deadline = time.monotonic() + 150
    while info.get("state") in ("", "idle", "running") and time.monotonic() < deadline:
        time.sleep(2)
        try:
            _, snap = get("/api/local-vlm/status", timeout=6)
            info = dict(snap.get("prewarm") or {})
        except Exception:
            break
    return info


def main() -> int:
    reason, snapshot = dependencies()
    if reason:
        if REQUIRED:
            ok("真实 SLO 依赖齐全", False, reason)
        else:
            print("SKIP PERF " + reason + "（设 ZHIYIN_REAL_SLO_REQUIRED=1 可强制失败）")
        return 1 if FAIL else 0

    print("依赖：BFF %s · 本地模型 %s · 云端 %s" %
          (BASE, snapshot.get("model"), "qwen"))
    prewarm = wait_prewarm(snapshot)
    ok("本机模型预热未失败", prewarm.get("state") != "failed", str(prewarm))
    print("预热状态：%s" % json.dumps(prewarm, ensure_ascii=False))

    user = "slo_%d" % random.randint(100000, 999999)
    try:
        post("/api/auth/register", {"identifier": user, "password": "Test@12345"})
        status, _, _ = post("/api/auth/password/login",
                            {"identifier": user, "password": "Test@12345"})
        ok("SLO 测试账号登录", status == 200, "status=%d" % status)

        # 1. 首次润色：预热把冷加载移出用户请求，超时即 FAIL。
        status, body, elapsed = post("/api/resume-polish", POLISH)
        TIMINGS["polish_first"] = elapsed
        ok("首次润色 200 且真走本机模型", status == 200 and
           (body.get("model_mode") == "local") and not body.get("fallback_reason"),
           "%s %s fallback=%s" % (status, str(body.get("error") or "")[:120],
                                  body.get("fallback_reason")))
        slo("首次润色", elapsed, SLO["polish_first"], 15.0)

        status, body, elapsed = post("/api/resume-polish", POLISH)
        TIMINGS["polish_warm"] = elapsed
        ok("热态润色 200", status == 200, "status=%d" % status)
        slo("热态润色", elapsed, SLO["polish_warm"], 3.0)

        # 2. 洞察上下文：首次含 embedding 模型加载，第二次才有稳定基线。
        status, body, elapsed = post("/api/insight/context", INSIGHT_CTX)
        TIMINGS["insight_first"] = elapsed
        ok("首次洞察上下文 200", status == 200 and body.get("ok") is True,
           "%s %s" % (status, str(body.get("error") or "")[:120]))
        slo("首次洞察上下文", elapsed, SLO["insight_first"], 15.0)

        status, body, elapsed = post("/api/insight/context", INSIGHT_CTX)
        TIMINGS["insight_warm"] = elapsed
        ok("热态洞察上下文 200", status == 200 and body.get("ok") is True,
           "status=%d" % status)
        slo("热态洞察上下文", elapsed, SLO["insight_warm"], 3.0)

        # 3. 面试报告：云端模型方差大，取 3 次样本，对中位数与最坏值同时硬断言。
        report_samples: list[float] = []
        for i in range(3):
            status, body, elapsed = post("/api/llm", REPORT)
            report_samples.append(elapsed)
            data = body.get("data") or {}
            report = data.get("report") or data
            ok("面试报告第 %d 次 200 且过校验" % (i + 1),
               status == 200 and body.get("validated") is True and
               isinstance(report.get("fact_check"), dict),
               "%s %s" % (status, str(body.get("error") or "")[:120]))
        TIMINGS["report_samples"] = report_samples
        median = round(statistics.median(report_samples), 3)
        worst = round(max(report_samples), 3)
        TIMINGS["report_median"] = median
        TIMINGS["report_worst"] = worst
        slo("面试报告中位数", median, SLO["report_median"], 15.0)
        slo("面试报告最坏值", worst, SLO["report_worst"], 15.0)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        ok("真实调用未中断", False, "%s: %s" % (type(exc).__name__, str(exc)[:160]))

    OUT.mkdir(parents=True, exist_ok=True)
    result = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base": BASE, "slo": SLO, "timings": TIMINGS,
        "prewarm": prewarm, "pass": PASS, "fail": FAIL,
    }
    (OUT / "_real_slo_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("耗时：%s" % json.dumps(TIMINGS, ensure_ascii=False))
    print("证据：%s" % (OUT / "_real_slo_result.json"))
    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
