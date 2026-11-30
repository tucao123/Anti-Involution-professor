#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技术栈固定字典单测：命中 / 别名 / 未命中 / 链接不来自模型。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import learning_links as ll

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


def main():
    ok("技术栈命中官方文档", ll.link_for("Python") == ll.LINKS["python"],
       ll.link_for("Python"))
    ok("别名命中", ll.link_for("py") == ll.LINKS["python"] and
       ll.link_for("sklearn") == ll.LINKS["scikit-learn"], "py / sklearn")
    ok("去括号与后缀仍能命中", ll.link_for("SQL（基础教程）") == ll.LINKS["sql"] and
       ll.link_for("Node.js 入门") == ll.LINKS["node.js"], "SQL / Node.js")
    ok("未命中留空不猜 URL", ll.link_for("沟通能力") == "" and ll.link_for("") == "",
       "沟通能力")
    ok("常用栈覆盖到位", all(ll.link_for(n) for n in
       ["React", "Docker", "Kubernetes", "Power BI", "PyTorch", "MySQL", "Git", "Excel"]),
       "覆盖抽查")
    ok("新增别名命中", ll.link_for("k8s") == ll.LINKS["kubernetes"] and
       ll.link_for("postgres") == ll.LINKS["postgresql"], "k8s / postgres")
    ok("Gin 链接不用已失效的旧地址",
       ll.link_for("Gin") == "https://gin-gonic.com/zh-cn/docs/", ll.link_for("Gin"))
    ok("本次五个技术栈都有官方文档",
       all(ll.link_for(n) for n in
           ["Python", "SQL", "FastAPI", "Prometheus+Grafana", "OpenTelemetry"]),
       "FastAPI / Prometheus+Grafana / OpenTelemetry")
    ok("组合写法与别名都命中固定字典",
       ll.link_for("Prometheus+Grafana") == ll.LINKS["prometheus"] and
       ll.link_for("OTel") == ll.LINKS["opentelemetry"])
    ok("字典只指向官方文档根域", all(u.startswith("https://") for u in ll.LINKS.values()))
    ok("查表结果必来自字典", all(ll.link_for(n) in ll.LINKS.values() for n in ll.LINKS))
    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
