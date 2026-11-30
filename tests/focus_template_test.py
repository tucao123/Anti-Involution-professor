#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重点聚焦模板回归：blue bar 排版 / 全润色字段 / 照片空框 / 内容不缩水。"""
from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import docx_template  # noqa: E402
import local_vlm  # noqa: E402
from docx import Document  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import build_focus_template as focus  # noqa: E402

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
    raw = focus.build()
    slots = docx_template.scan(raw)
    want = ["summary", "education", "experiences", "projects", "skills",
            "certificates", "name", "target_role", "contact"]
    ok("全部润色字段有占位符", all(s in slots for s in want), str(slots))
    ok("模板无外链资源", not docx_template.has_external_refs(raw))

    doc = Document(io.BytesIO(raw))
    photo = doc.tables[0].rows[0].cells[1]
    ok("照片框留空由用户填写", not "".join(p.text for p in photo.paragraphs).strip(),
       str([p.text for p in photo.paragraphs]))
    from docx.oxml.ns import qn
    headings = [p for p in doc.paragraphs if p.text.strip() in
                ("个人简介", "教育背景", "工作经历", "项目经历", "专业技能", "证书与荣誉")]
    ok("章节标题为 bar 样式", len(headings) == 6 and all(
        p._p.find(qn("w:pPr")).find(qn("w:pBdr")).find(qn("w:left")) is not None
        for p in headings), str(len(headings)))

    fields = {k: "值-" + k for k in want}
    fields["experiences"] = ["经历一", "经历二"]
    fields["projects"] = ["项目一"]
    fields["certificates"] = ["证书一"]
    filled = docx_template.render(raw, fields)
    text = "".join(p.text for p in docx_template._paragraphs(Document(io.BytesIO(filled))))
    ok("占位符全部被填充", "{{" not in text and "值-summary" in text and "经历二" in text)
    ok("导出仍是合法 DOCX", filled[:2] == b"PK")

    # 内容不缩水：长经历被模型压缩时必须回退原文（已脱敏）。
    long_exp = "数据分析项目：使用 Python 与 SQL 清洗用户行为数据，构建留存漏斗，输出周报支撑运营决策"
    aligned = local_vlm._align_polish(
        {"polished": {"summary": "熟悉数据。", "experiences": ["做数据分析"], "skills": "SQL"}},
        {"summary": "熟悉 Python 与 SQL，做过用户行为分析与报表。",
         "experiences": [long_exp], "skills": "Python, SQL"})
    got = aligned["polished"]["experiences"][0]
    ok("长经历润色不得缩水", got == long_exp, str(got))
    ok("概述与技能不得缩水", aligned["polished"]["summary"].startswith("熟悉 Python 与 SQL")
       and aligned["polished"]["skills"] == "Python、SQL", str(aligned))
    ok("短指令要求保留事实与结果",
       "保留原文的事实、数字、专有名词和动作结果" in local_vlm.POLISH_LINE_INSTRUCTION)
    field = local_vlm.ResumeExtract.model_fields["experience_context"]
    ok("解析上下文上限放宽到 1200 字 / 20 条",
       "max_length=1200" in str(field.annotation) and
       any(getattr(m, "max_length", None) == 20 for m in field.metadata))

    print("\n%d PASS / %d FAIL" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
