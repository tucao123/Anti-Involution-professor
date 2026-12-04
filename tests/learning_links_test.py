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
    # AI / LLM 工程栈：此前整片缺失，本轮补齐并锁住
    ai_stacks = ["LangChain", "LangGraph", "LangSmith", "LlamaIndex", "OpenAI",
                 "Anthropic", "Hugging Face", "Transformers", "Ollama", "vLLM",
                 "SGLang", "Milvus", "Pinecone", "Chroma", "Qdrant", "FAISS",
                 "LanceDB", "Dify", "RAGFlow", "N8n", "Haystack", "CrewAI",
                 "LiteLLM", "LangFuse", "MLflow", "Gradio", "Streamlit"]
    ok("AI/LLM 栈全部命中官方入口", all(ll.link_for(n) for n in ai_stacks),
       ",".join(n for n in ai_stacks if not ll.link_for(n)))
    ok("AI 栈确实进了固定表", all(ll.link_for(n) in ll.LINKS.values() for n in ai_stacks),
       "白名单来源校验")
    ok("新增别名命中", all(ll.link_for(a) for a in
       ["hf", "lc", "sbert", "paddle", "googlecloud", "鸿蒙", "达梦", "小程序"]),
       "hf/lc/sbert/paddle/鸿蒙/达梦/小程序")
    ok("中文别名指向正确条目", ll.link_for("达梦") == ll.LINKS["dameng"] and
       ll.link_for("鸿蒙") == ll.LINKS["harmonyos"] and
       ll.link_for("小程序") == ll.LINKS["wechat mini program"], "中文别名")
    ok("回答文本扫出新补的 AI 技术", {d["title"].lower() for d in
       ll.links_in_text("我用 LangChain 加 FAISS 做了 RAG")} >=
       {"langchain", "faiss"}, "links_in_text AI 栈")
    ok("白名单规模不低于 300 项", len(ll.LINKS) >= 300, "当前 %d" % len(ll.LINKS))
    ok("失效地址已修正", ll.link_for("LangSmith") == "https://docs.langchain.com/langsmith/home" and
       ll.link_for("Element Plus") == "https://element-plus.org/zh-CN/guide/installation.html" and
       ll.link_for("DeepSpeed") == "https://www.deepspeed.ai/", "404 修正")
    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
