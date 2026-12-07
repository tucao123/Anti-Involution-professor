#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R-M 换简历矩阵：所有启用模板 × 多份差异明显的简历。

防止「某一份简历字段串位 / 内容丢失 / 模板组件被吞」这类问题复发：
每个组合都核对组件签名、字段归位、内容逐字保留、简历之间不串味。
不依赖外部服务，直接用 TestClient 走真实导出路由。
"""
from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import docx_template  # noqa: E402
import resume_templates as store  # noqa: E402
import server  # noqa: E402

PASS = FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "-", detail)


# 结构差异：全字段多条目 / 大量空字段 / 接近限长的长文本 / 特殊字符与组合联系方式。
SAMPLES = (
    {"tag": "矩阵甲", "name": "矩阵甲", "contact": "13800000001",
     "email": "jia@example.com", "school": "甲大学", "age": "21岁", "politics": "共青团员",
     "target_role": "后端工程师", "summary": "第一句完整自述。第二句带！标点。第三句带？问号。",
     "education": "2021.09-2025.06 甲大学 计算机科学与技术 综测排名：3/120 主修课程：数据结构、操作系统、计算机网络",
     "experiences": ["甲公司：负责订单服务，使用 Go 与 MySQL，QPS 提升 30%",
                     "乙公司：负责数据管道，使用 Python 与 Spark"],
     "skills": "Go、MySQL、Python、Spark",
     "projects": ["项目甲之一：构建 RESTful API", "项目甲之二：实现日志分析", "项目甲之三：做容量规划"],
     "certificates": ["证书甲之一", "证书甲之二", "证书甲之三"]},
    {"tag": "矩阵乙", "name": "矩阵乙", "contact": "13800000002",
     "target_role": "算法工程师", "summary": "只有一句简介。", "education": "本科 数学",
     "experiences": [], "skills": "", "projects": ["项目乙"], "certificates": []},
    {"tag": "矩阵丙", "name": "矩阵丙", "contact": "13800000003",
     "email": "bing@example.com", "school": "丙大学", "age": "25岁", "politics": "中共党员",
     "target_role": "数据工程师",
     "summary": "长期数据建设经验。" * 60,
     "education": "2020.09-2024.06 丙大学 统计学 综测排名：8/200 主修课程：" + "概率论、数理统计、" * 30,
     "experiences": ["丙公司：负责" + "高并发数据链路建设与稳定性治理、" * 20],
     "skills": "Python、SQL、Spark、Flink、Kafka、Docker、Kubernetes、Git",
     "projects": ["项目丙之一：" + "构建指标体系并落地看板、" * 20,
                  "项目丙之二：" + "完成实时链路改造、" * 20],
     "certificates": ["证书丙之一", "证书丙之二"]},
    {"tag": "矩阵丁", "name": "矩阵丁", "contact": "13800000004 / ding@example.com",
     "school": "丁大学", "age": "23岁", "politics": "群众",
     "target_role": "前端工程师 <高级> & \"资深\"",
     "summary": "含 & < > \" ' 及中文（括号）、顿号，还有 C++ / Node.js 混排。",
     "education": "2022.09-2026.06 丁大学 软件工程 专业排名：1/60 主修课程：前端工程化、TypeScript",
     "experiences": ["丁公司：做 <组件库> 与 & 设计系统"],
     "skills": "TypeScript、React、Node.js、C++",
     "projects": ["项目丁：\"可视化\" & <图表>平台"],
     "certificates": ["证书丁 & 一"]},
)

COMPONENT_TAGS = ("pict", "drawing")


def signature(data: bytes):
    """模板组件签名：标签计数 + 组件 id 序列，文本变化不影响它。"""
    with ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", "ignore")
    return (
        tuple(xml.count("<w:" + tag) for tag in COMPONENT_TAGS),
        xml.count("<v:shape"),
        xml.count("<v:imagedata"),
        xml.count("<wp:docPr"),
        xml.count("<a:blip"),
        tuple(re.findall(r'<v:shape[^>]*\sid="([^"]+)"', xml)),
        tuple(re.findall(r'<v:imagedata[^>]*\s(?:r:)?id="([^"]+)"', xml)),
    )


def visible_text(doc: Document) -> str:
    return "\n".join(p.text for p in docx_template._paragraphs(doc))


def atoms(sample: dict, slot: str) -> list[str]:
    """按导出路由的确定性拆段规则，给出该字段应逐字保留的最小片段。"""
    value = sample.get(slot) or ""
    if slot == "projects":
        # 渲染层把「项目名：内容」拆成加粗标题段 + 正文段，原串不再连续存在。
        items = value if isinstance(value, list) else [value]
        pieces = []
        for item in items:
            text = str(item).strip()
            if not text:
                continue
            parts = docx_template.split_project_parts(text)
            pieces.extend((p for p in parts if p) if parts else (text,))
        return [x for x in pieces if x and len(x) >= 2]
    if slot in ("experiences", "certificates"):
        items = value if isinstance(value, list) else [value]
        return [x.strip() for x in items if x and x.strip()]
    if slot == "summary":
        return [x.strip() for x in re.split(r"(?<=[。！？!?])", str(value)) if x.strip()]
    if slot == "education":
        # 与导出边界同一套确定性拆段：只核对拆出的原文片段是否逐字保留。
        import routers.resume_templates as export_router
        return export_router._split_education(str(value))
    if slot == "contact":
        # 组合联系方式在导出边界拆成手机号 / 邮箱两栏，原串不再连续存在。
        return [x.strip() for x in re.split(r"\s*[/，,；;]\s*", str(value)) if x.strip()]
    if slot == "skills":
        return [x.strip() for x in re.split(r"[、，,；;]", str(value)) if x.strip()]
    return [str(value)] if str(value).strip() else []


def main():
    client = TestClient(server.app)
    from auth_test_helper import register_session
    register_session(client, tag="mx")
    templates = [t["meta"] for t in store.list_enabled()]
    ok("存在可测的启用模板", bool(templates), str(templates))

    outputs: dict[tuple[str, str], str] = {}
    for meta in templates:
        tid = meta["id"]
        raw = store.read_docx(tid)
        if raw is None:
            ok("%s 模板原件可读" % tid, False, "missing docx")
            continue
        base_sig = signature(raw)
        slots = set(meta.get("slots") or [])
        for sample in SAMPLES:
            label = "%s × %s" % (tid, sample["tag"])
            payload = {k: v for k, v in sample.items() if k != "tag"}
            payload["template_id"] = tid
            resp = client.post("/api/resume-export", json=payload)
            ok(label + " 导出成功", resp.status_code == 200,
               "%s %s" % (resp.status_code, resp.text[:150]))
            if resp.status_code != 200:
                continue
            doc = Document(io.BytesIO(resp.content))
            text = visible_text(doc)
            outputs[(tid, sample["tag"])] = text
            # 组件签名不变量：不得引入模板以外的新 shape id，且模板原有 id 全部保留。
            # blue_photo_free 没有 skills 槽位，技能段靠补章生成，会新增 1 个无 id
            # 的 pict 下滑线（带 id 会重复 WS_Shape_8）——这是预期版式行为，
            # 故用 id 集合比较而非组件总数严格相等。模板自身有重复 TextBox id，属原件设计。
            from collections import Counter
            out_sig = signature(resp.content)
            base_ids, out_ids = Counter(base_sig[5]), Counter(out_sig[5])
            ok(label + " 组件 id 不越界且保留模板原件",
               set(out_ids) <= set(base_ids) and all(out_ids[k] >= v for k, v in base_ids.items()),
               "%s -> %s" % (base_sig, out_sig))
            ok(label + " 无残留占位符", "{{" not in text, text[:160])
            for slot in slots:
                for piece in atoms(sample, slot):
                    if len(piece) < 2:
                        continue
                    ok(label + " %s 逐字保留：%s" % (slot, piece[:18]),
                       piece in text, "missing in output")
            if "projects" in slots and sample.get("projects"):
                entries = [docx_template.split_project_parts(str(x).strip())
                           for x in sample["projects"]]
                names = [entry[0] for entry in entries if entry]
                times = [entry[1] for entry in entries if entry and entry[1]]
                if names:
                    bold_texts = {p.text.strip() for p in doc.paragraphs
                                  if p.text.strip() and
                                  all(r.bold for r in p.runs if r.text.strip())}
                    ok(label + " 项目名独立成行且加粗",
                       all(any(name in text for text in bold_texts) for name in names),
                       str(bold_texts))
                    ok(label + " 项目时间跟随标题行加粗",
                       all(any(time in text for text in bold_texts) for time in times),
                       str((times, bold_texts)))

    # 同一模板内，不同简历的独有内容不能串味。
    for meta in templates:
        tid = meta["id"]
        for first in SAMPLES:
            for second in SAMPLES:
                if first is second:
                    continue
                out = outputs.get((tid, first["tag"]), "")
                own = first["tag"]
                ok("%s %s 不含 %s 的独有内容" % (tid, first["tag"], second["tag"]),
                   not out or (own in out and second["tag"] not in out),
                   "cross-contamination")

    # 身份字段必须各归其位（模板有槽位时才要求）。
    custom = store.read_docx("blue_photo_free")
    if custom is not None:
        sample = SAMPLES[0]
        resp = client.post("/api/resume-export", json={**{k: v for k, v in sample.items()
                                                          if k != "tag"},
                                                        "template_id": "blue_photo_free"})
        if resp.status_code == 200:
            boxes = [p.text for p in docx_template._textbox_paragraphs(
                Document(io.BytesIO(resp.content)))]
            for label, value in (("姓名", sample["name"]), ("手机号码", sample["contact"]),
                                 ("邮箱", sample["email"]), ("毕业院校", sample["school"]),
                                 ("年龄", sample["age"]), ("政治面貌", sample["politics"])):
                ok("身份字段归位：" + label,
                   any(label + "：" + value in x for x in boxes), str(boxes))

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
