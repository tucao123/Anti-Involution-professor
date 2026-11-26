#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防止两份 workbench.html 手工同步漂移：内容必须逐字节一致。

服务端实际提供根目录 workbench.html；web/public/workbench.html 是 Next.js 构建副本。
历史多次靠人工 cp 同步导致改版只对一半生效，这里在回归套件里做硬校验。
"""
from pathlib import Path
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
    print("\n%d PASS / %d FAIL" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
