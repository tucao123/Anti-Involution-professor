#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把用户提供的真实简历转成唯一默认 DOCX 模板（方案 3.1.1）。

保留原件段落样式 / 表格边框 / 章节顺序，只把具体事实换成 9 槽位白名单占位符。
源简历把三个项目写在「工作经历」标题下、任职写在表格里：本脚本按语义归位，
项目 → {{projects}}，任职表 → {{experiences}}，避免导出时两个章节串位。
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import docx_template  # noqa: E402
from docx import Document  # noqa: E402

# 源简历可用 ZHIYIN_TEMPLATE_SRC 指定；默认取项目内已脱敏模板，保证脚本可复现
SRC = Path(os.environ.get("ZHIYIN_TEMPLATE_SRC") or (ROOT / "data" / "default_template" / "default.docx"))
OUT = ROOT / "data" / "default_template" / "default.docx"
TEMPLATE_ID = "default"

# 样例事实残留：数字 / 英文 / 明确实体词。占位符先剔除再判定。
_ENTITY = re.compile(r"张xxx|字节跳动|阿里巴巴|西安电子科技大学|北京邮电大学|人工智能|Agent工程师")
_DIGIT = re.compile(r"\d|[零〇一二三四五六七八九十百千万两]+")
_ASCII = re.compile(r"[A-Za-z]{2,}")


def set_text(paragraph, text: str) -> None:
    """保留首个 run 的字体样式，整段替换为占位符或空串。"""
    runs = list(paragraph.runs)
    if not runs:
        paragraph.add_run(text)
        return
    runs[0].text = text
    for run in runs[1:]:
        run.text = ""


def residual(raw: bytes) -> list[str]:
    """扫描转换结果：除白名单占位符与中文标题外，不得残留任何样例事实。"""
    doc = Document(io.BytesIO(raw))
    bad: list[str] = []
    for paragraph in docx_template._paragraphs(doc):
        text = paragraph.text.strip()
        if not text:
            continue
        visible = re.sub(r"\{\{\s*[A-Za-z_]+\s*\}\}", "", text)
        if _ENTITY.search(visible) or _DIGIT.search(visible) or _ASCII.search(visible):
            bad.append(text[:80])
    return bad


def convert(raw: bytes) -> bytes:
    doc = Document(io.BytesIO(raw))
    tables = doc.tables
    if len(tables) < 5:
        raise ValueError("源简历表格结构与预期不符，拒绝转换")

    # 顶部信息表：姓名 / 求职意向 / 联系方式。其余标签（微信 / 籍贯 / 工作年限等）
    # 不在 9 槽位白名单内，清空但保留空段落以维持表格高度与边框。
    info = tables[0].cell(0, 0)
    set_text(info.paragraphs[0], "姓名：{{name}}  求职意向：{{target_role}}")
    set_text(info.paragraphs[1], "联系方式：{{contact}}")
    for paragraph in info.paragraphs[2:]:
        set_text(paragraph, "")

    # 教育表：两段教育合并进一个多行占位符，时间由用户填写时一并给出。
    set_text(tables[1].cell(0, 0).paragraphs[0], "{{education}}")
    for row_index, row in enumerate(tables[1].rows):
        for cell_index, cell in enumerate(row.cells):
            if row_index == 0 and cell_index == 0:
                continue
            for paragraph in cell.paragraphs:
                set_text(paragraph, "")

    # 任职表：只保留一张承载 {{experiences}}，删掉两张重复的空任职表。
    set_text(tables[2].cell(0, 0).paragraphs[0], "{{experiences}}")
    for cell in (tables[2].cell(0, 1), tables[3].cell(0, 0),
                 tables[3].cell(0, 1), tables[4].cell(0, 0), tables[4].cell(0, 1)):
        for paragraph in cell.paragraphs:
            set_text(paragraph, "")
    for table in (tables[3], tables[4]):
        element = table._element
        element.getparent().remove(element)

    paragraphs = [p for p in doc.paragraphs]
    headings = {p.text.strip(): p for p in paragraphs if p.text.strip()}
    if "荣誉奖项" not in headings or "工作经历" not in headings or "专业技能" not in headings:
        raise ValueError("源简历章节缺失，拒绝转换")

    def section_range(start_text: str, end_text: str) -> list:
        start = next(i for i, p in enumerate(paragraphs) if p.text.strip() == start_text)
        end = next((i for i, p in enumerate(paragraphs)
                    if i > start and p.text.strip() == end_text), len(paragraphs))
        return paragraphs[start + 1:end]

    def fill_section(start_text: str, end_text: str, slot: str) -> None:
        """章节第一段放占位符，其余清空但保留空段落，维持原有行距与版式。"""
        placed = False
        for paragraph in section_range(start_text, end_text):
            if not paragraph.text.strip():
                continue
            set_text(paragraph, "" if placed else "{{" + slot + "}}")
            placed = True

    fill_section("荣誉奖项", "工作经历", "certificates")

    # 源简历的「工作经历」标题下面其实是三个项目：标题改名，内容归 {{projects}}。
    set_text(headings["工作经历"], "项目经历")
    fill_section("项目经历", "专业技能", "projects")

    skills_start = next(i for i, p in enumerate(paragraphs) if p.text.strip() == "专业技能")
    tail = [p for p in paragraphs[skills_start + 1:] if p.text.strip()]
    if tail:
        set_text(tail[0], "{{skills}}")
    for paragraph in tail[1:]:
        set_text(paragraph, "")

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def main() -> None:
    source = Path(next((arg for arg in sys.argv[1:] if not arg.startswith("--")), str(SRC)))
    if not source.is_file():
        raise SystemExit("源简历不存在：" + str(source))
    source_doc = Document(str(source))
    # 话术提取源：模板转换后事实已清空，骨架只能从原始简历抽（方案 4.8）。
    # 属管理员提供的素材，与用户运行时简历隔离，存放在 .templates/phrases/sources/。
    phrase_dir = ROOT / ".templates" / "phrases" / "sources"
    phrase_dir.mkdir(parents=True, exist_ok=True)
    (phrase_dir / "default_source.txt").write_text(
        "\n".join(p.text for p in source_doc.paragraphs if p.text.strip()), encoding="utf-8")

    result = convert(source.read_bytes())
    warnings = residual(result)
    slots = docx_template.scan(result)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(result)

    report = {"source": str(source), "slots": slots, "residual": warnings,
              "output": str(OUT.relative_to(ROOT))}
    (OUT.parent / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    if warnings:
        raise SystemExit("事实残留未清零，模板不得入库")

    if "--import" in sys.argv:
        import resume_templates as store
        meta = store.save_docx({
            "id": TEMPLATE_ID, "name": "默认排版",
            "description": "由用户提供简历转换，保留原版式，事实已全部占位符化",
            "category": "默认", "rank": 0, "score": 0, "enabled": True,
        }, result)
        print("imported:", meta["id"], "slots:", meta["slots"], "store:", store.ROOT)


if __name__ == "__main__":
    main()
