#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防止两份 workbench.html 手工同步漂移：内容必须逐字节一致。

服务端实际提供根目录 workbench.html；web/public/workbench.html 是 Next.js 构建副本。
历史多次靠人工 cp 同步导致改版只对一半生效，这里在回归套件里做硬校验。
"""
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
A = ROOT / "workbench.html"
B = ROOT / "web" / "public" / "workbench.html"

passed = 0
failed = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print("PASS " + label)
    else:
        failed += 1
        print("FAIL " + label + ("  -> " + detail if detail else ""))


def main() -> int:
    check("两份 workbench.html 都存在", A.exists() and B.exists())
    if A.exists() and B.exists():
        a = A.read_bytes()
        b = B.read_bytes()
        check("两份 workbench.html 内容一致（无手工同步漂移）", a == b,
              "root=%d bytes, public=%d bytes" % (len(a), len(b)))
        text = A.read_text(encoding="utf-8")
        check("长耗时调用有阶段性进度提示与冷启动说明",
              text.count("stageProgress(") >= 4 and "首次加载约 1 分钟" in text)
        check("面试逐题与报告有明确阶段状态",
              text.count("ivStage(") >= 5 and "正在生成面试报告" in text)
        check("润色请求带解析会话与手改覆盖字段",
              "payload.session_id=RP.parseSessionId" in text and
              "payload.session_overrides=" in text and "RP.parseFields=" in text)
        node = shutil.which("node")
        if node:
            scripts = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", text, re.S))
            probe = ROOT / "tests" / "out" / "_wb_check.js"
            probe.parent.mkdir(parents=True, exist_ok=True)
            probe.write_text(scripts, encoding="utf-8")
            result = subprocess.run([node, "--check", str(probe)],
                                    capture_output=True, text=True)
            check("页面内联脚本语法通过", result.returncode == 0, result.stderr[:200])
    print("\n%d PASS / %d FAIL" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
