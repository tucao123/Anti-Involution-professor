#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从爬虫 CSV + 源 DOCX 提取简历模板，转换为项目可导入的占位符 DOCX。

默认只生成 data/resume_template_import/；加 --import 会同时写入 .templates/resume/。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import docx_template  # noqa: E402
from docx import Document  # noqa: E402

SEED_BASE = Path(os.environ.get("ZHIYIN_SEED_BASE") or (ROOT.parent / "Crawl-information-script"))
DEFAULT_CSV = SEED_BASE / "output" / "02_简历模板" / "简历模板内容.csv"
DEFAULT_DOCX_DIR = DEFAULT_CSV.parent / "docx"
DEFAULT_OUT = ROOT / "data" / "resume_template_import"

SLOTS = ("name", "target_role", "contact", "summary", "education",
         "experiences", "skills", "projects", "certificates")

ROLE_SLUG = {
    "技术岗": "tech",
    "应届生 / 校招": "fresh",
    "英文简历 / 空白版": "en",
    "个人简历表格": "form",
    "经典单栏": "classic",
    "转行 / 技能优先": "career",
    "双栏侧边": "side",
}

SECTIONS = OrderedDict([
    ("summary", ("个人简介", "自我评价", "自我描述", "个人概况", "个人优势",
                 "SUMMARY", "PROFILE", "PROFESSIONAL SUMMARY", "ABOUT ME")),
    ("skills", ("技术栈", "专业技能", "技能与证书", "技能",
                "TECHNICAL SKILLS", "CORE COMPETENCIES", "SKILLS")),
    ("experiences", ("工作经历", "实习经历", "工作经验", "职业经历",
                     "WORK EXPERIENCE", "EMPLOYMENT", "EXPERIENCE")),
    ("projects", ("项目经历", "项目经验", "PROJECT EXPERIENCE", "PROJECTS")),
    ("education", ("教育背景", "教育经历", "学习经历", "ACADEMIC BACKGROUND", "EDUCATION")),
    ("certificates", ("资格证书", "所获证书", "证书", "荣誉", "CERTIFICATES", "AWARDS", "HONORS")),
])

LABEL_MAP = {
    "姓名": "name", "联系电话": "contact", "电子邮箱": "contact", "邮箱": "contact",
    "手机": "contact", "电话": "contact", "联系方式": "contact", "现居住地": "contact",
    "求职意向": "target_role", "教育经历": "education", "教育背景": "education",
    "工作经历": "experiences", "实习经历": "experiences", "项目经历": "projects",
    "技能与证书": "skills", "专业技能": "skills", "技能": "skills",
    "自我评价": "summary", "个人简介": "summary", "证书": "certificates", "荣誉": "certificates",
}

KEEP_LABELS = set(LABEL_MAP) | {"家庭主要成员", "照片", "性别", "出生年月", "籍贯",
                                "学历", "工作年限", "政治面貌", "婚姻状况", "健康状况"}

# 英文标题一律中文化；模板名 / 岗位标签也同步改成中文，避免库里残留英文模板。
HEADING_ZH = {
    "SUMMARY": "个人简介", "PROFILE": "个人简介", "PROFESSIONAL SUMMARY": "个人简介",
    "ABOUT ME": "个人简介", "EXPERIENCE": "工作经历", "WORK EXPERIENCE": "工作经历",
    "EMPLOYMENT": "工作经历", "PROJECTS": "项目经历", "PROJECT EXPERIENCE": "项目经历",
    "EDUCATION": "教育背景", "ACADEMIC BACKGROUND": "教育背景",
    "SKILLS": "技能与证书", "TECHNICAL SKILLS": "技能与证书",
    "CORE COMPETENCIES": "技能与证书", "CERTIFICATES": "证书与荣誉",
    "AWARDS": "证书与荣誉", "HONORS": "证书与荣誉", "CONTACT": "联系方式",
    "CONTACT INFORMATION": "联系方式",
}

LOCALIZED_NAMES = {
    "English Resume · Classic Blue": "经典蓝 · 单栏简历",
    "English Resume · Minimal Black": "极简黑 · 单栏简历",
    "英文简历 · 中英对照注释版": "中英对照注释版 · 单栏简历",
}
LOCALIZED_ROLES = {"英文简历 / 空白版": "通用空白版"}

CATEGORY = {
    "技术岗": "技术岗",
    "应届生 / 校招": "应届校招",
    "个人简历表格": "表格简历",
    "经典单栏": "经典单栏",
    "双栏侧边": "双栏侧边",
    "转行 / 技能优先": "转行技能",
    "英文简历 / 空白版": "通用空白",
}

MIN_SCORE = 1  # 推荐度 <= 0 视为差模板，不提取、不导入

AD_MARKERS = ("模板来自", "棱镜简历", "prismresume", "Template from",
              "Delete this line", "可在线编辑", "使用前请删除")

PHONE = re.compile(r"(?:\+?86[\s-]?)?1[3-9]\d{9}|(?:\(\d{3}\)|\b\d{3})[\s.-]?\d{3}[\s.-]?\d{4}")
EMAIL = re.compile(r"[\w.?+-]+@[\w.-]+\.[A-Za-z]{2,}")
FACT = re.compile(r"1[3-9]\d{9}|(?:\(\d{3}\)|\b\d{3})[\s.-]?\d{3}[\s.-]?\d{4}|\b\d{4,}\b")


def norm(value: str) -> str:
    return re.sub(r"[\s\u3000:：·•\-—_（）()]+", "", value or "").upper()


def set_text(paragraph, text: str) -> None:
    """保留首个 run 的样式，把整段替换为一个值。"""
    runs = list(paragraph.runs)
    if not runs:
        paragraph.add_run(text)
        return
    runs[0].text = text
    for run in runs[1:]:
        run.text = ""


def is_ad(text: str) -> bool:
    low = text.lower()
    return any(marker.lower() in low for marker in AD_MARKERS)


def section_of(text: str) -> str | None:
    value = norm(text)
    if not value or len(value) > 26:
        return None
    for slot, words in SECTIONS.items():
        for word in words:
            candidate = norm(word)
            if value == candidate or (candidate in value and len(value) <= len(candidate) + 4):
                return slot
    return None


def has_target(text: str) -> bool:
    value = norm(text)
    return "求职意向" in value or "TARGET" in value or "应聘岗位" in value


def looks_like_contact(text: str) -> bool:
    return bool(EMAIL.search(text) or PHONE.search(text)
                or norm(text) in {"联系方式", "CONTACT", "CONTACTINFORMATION"}
                or "求职意向" in text or "Target:" in text or "TARGET:" in text)


def cell_paragraphs(cell):
    for paragraph in cell.paragraphs:
        yield paragraph
    for table in cell.tables:
        for row in table.rows:
            for nested in row.cells:
                yield from cell_paragraphs(nested)


def convert(raw: bytes) -> tuple[bytes, list[str], list[str]]:
    """替换示例内容为占位符，返回 (docx字节, slots, 残留告警)。"""
    doc = Document(io.BytesIO(raw))
    all_paragraphs = list(docx_template._paragraphs(doc))
    processed: set[int] = set()
    warnings: list[str] = []

    # 表格里的「标签 + 空格」结构：把相邻值单元格换成占位符。
    for table in doc.tables:
        for row in table.rows:
            cells = list(row.cells)
            for index, cell in enumerate(cells[:-1]):
                slot = LABEL_MAP.get(norm(cell.text))
                if not slot:
                    continue
                values = [p for p in cell_paragraphs(cells[index + 1]) if p.text.strip()]
                if values:
                    set_text(values[0], "{{" + slot + "}}")
                    processed.add(id(values[0]))
                    for paragraph in values[1:]:
                        set_text(paragraph, "")
                        processed.add(id(paragraph))
                else:
                    target = cells[index + 1].paragraphs[0] if cells[index + 1].paragraphs \
                        else cells[index + 1].add_paragraph()
                    set_text(target, "{{" + slot + "}}")
                    processed.add(id(target))

    first = True
    current: str | None = None
    filled: set[str] = set()

    for paragraph in all_paragraphs:
        if id(paragraph) in processed:
            continue
        text = paragraph.text.strip()
        if not text:
            continue
        if is_ad(text):
            set_text(paragraph, "")
            continue
        if re.fullmatch(r"\{\{\s*[A-Za-z_]+\s*\}\}", text):
            continue  # 表格阶段已写入的占位符，不再二次清空

        section = section_of(text)
        if section:
            translated = HEADING_ZH.get(norm(text))
            if translated:
                set_text(paragraph, translated)
            current = section
            continue
        label = norm(text)
        if label in {"联系方式", "CONTACT", "CONTACTINFORMATION"}:
            if label != "联系方式":
                set_text(paragraph, "联系方式")
            current = "contact"
            continue
        if label in KEEP_LABELS:
            continue

        if first:
            if looks_like_contact(text):
                set_text(paragraph, "{{contact}} · {{target_role}}" if has_target(text) else "{{contact}}")
            else:
                set_text(paragraph, "{{name}} · {{target_role}}"
                         if has_target(text) or re.search(r"\d", text) else "{{name}}")
            first = False
            continue

        if looks_like_contact(text) and "contact" not in filled:
            set_text(paragraph, "{{contact}} · {{target_role}}" if has_target(text) else "{{contact}}")
            filled.add("contact")
            continue

        if current and current not in filled:
            set_text(paragraph, "{{" + current + "}}")
            filled.add(current)
            continue

        set_text(paragraph, "")

    buffer = io.BytesIO()
    doc.save(buffer)
    result = buffer.getvalue()
    slots = docx_template.scan(result)
    if not slots:
        # 极端情况：模板没有可识别段落，也要留下一个可填充入口。
        doc = Document(io.BytesIO(result))
        for paragraph in docx_template._paragraphs(doc):
            if paragraph.text.strip():
                set_text(paragraph, "{{name}}")
                break
        buffer = io.BytesIO()
        doc.save(buffer)
        result = buffer.getvalue()
        slots = docx_template.scan(result)

    for paragraph in docx_template._paragraphs(Document(io.BytesIO(result))):
        text = paragraph.text.strip()
        if text and not is_ad(text) and FACT.search(text) and not re.search(r"\{\{", text):
            warnings.append("事实残留：" + text[:60])
        visible = re.sub(r"\{\{[^}]+\}\}", "", text)
        if re.search(r"[A-Za-z]{3,}", visible):
            warnings.append("英文残留：" + text[:60])
    return result, slots, warnings[:5]


def load_groups(csv_path: Path) -> OrderedDict:
    groups: OrderedDict = OrderedDict()
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            filename = row["文件名"]
            if filename not in groups:
                groups[filename] = {"meta": row, "lines": []}
            groups[filename]["lines"].append(row)
    return groups


def make_id(role: str, index: int) -> str:
    return f"{ROLE_SLUG.get(role, 'tpl')}-{index:02d}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", default=str(DEFAULT_CSV))
    parser.add_argument("--docx-dir", default=str(DEFAULT_DOCX_DIR))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--import", dest="do_import", action="store_true",
                        help="同时写入项目模板库 .templates/resume/")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    docx_dir = Path(args.docx_dir)
    out_dir = Path(args.out)
    docx_out = out_dir / "docx"
    docx_out.mkdir(parents=True, exist_ok=True)

    groups = load_groups(csv_path)
    kept: list[dict] = []
    dropped: list[dict] = []

    for index, (filename, group) in enumerate(groups.items(), start=1):
        meta = group["meta"]
        original_role = meta["岗位"]
        template_id = make_id(original_role, index)
        name = LOCALIZED_NAMES.get(meta["模板名"], meta["模板名"])
        try:
            score = int(meta["推荐度"])
        except (TypeError, ValueError):
            score = 0
        if score < MIN_SCORE:
            dropped.append({"id": template_id, "name": name, "filename": filename, "score": score})
            continue
        source = docx_dir / filename
        if not source.is_file():
            print(f"[skip] 缺少源 DOCX: {source}", file=sys.stderr)
            continue
        converted, slots, warnings = convert(source.read_bytes())
        target = docx_out / filename
        target.write_bytes(converted)
        kept.append({
            "id": template_id,
            "name": name,
            "role": LOCALIZED_ROLES.get(original_role, original_role),
            "category": CATEGORY.get(original_role, "其他"),
            "source": meta["来源"],
            "style": meta["风格"],
            "score": score,
            "source_file": filename,
            "output_file": str(target.relative_to(ROOT)),
            "slots": slots,
            "line_count": len(group["lines"]),
            "residual_warnings": warnings,
        })

    # 内置「重点聚焦」模板：对照派简历 featured-423 的连续单页蓝条排版，
    # 覆盖全部润色字段，右侧照片框留空由用户自行插入；推荐度最高，默认排名第一。
    try:
        import build_focus_template as focus
        focus_raw = focus.build()
        focus_file = docx_out / "重点聚焦-蓝色单页.docx"
        focus_file.write_bytes(focus_raw)
        kept.append({
            "id": focus.TEMPLATE_ID,
            "name": focus.TEMPLATE_NAME,
            "role": "重点聚焦",
            "category": focus.CATEGORY,
            "source": "内置（对照 featured-423 排版）",
            "style": "连续单页 · 紧凑蓝条 · 照片框留空",
            "score": 999,
            "source_file": focus_file.name,
            "output_file": str(focus_file.relative_to(ROOT)),
            "slots": docx_template.scan(focus_raw),
            "line_count": 0,
            "residual_warnings": [],
        })
    except Exception as exc:
        print(f"[warn] 内置重点聚焦模板生成失败：{exc}", file=sys.stderr)

    kept.sort(key=lambda entry: (-entry["score"], entry["id"]))
    for rank, entry in enumerate(kept, start=1):
        entry["rank"] = rank
    manifest = kept

    for item in dropped:
        stale = docx_out / item["filename"]
        if stale.is_file():
            stale.unlink()

    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    by_category: OrderedDict[str, list[dict]] = OrderedDict()
    for entry in manifest:
        by_category.setdefault(entry["category"], []).append(entry)

    lines = ["# 简历模板清单", "",
             f"共 **{len(manifest)}** 套模板，按推荐度从高到低排名；"
             f"已剔除推荐度 ≤ 0 的低分模板 **{len(dropped)}** 套。",
             "源文件来自 `" + csv_path.name + "` 与同目录 `docx/`；输出 DOCX 已把示例事实替换为 `{{slot}}` 占位符。", ""]
    for category, items in by_category.items():
        lines.append(f"## {category}（{len(items)} 套）")
        for entry in items:
            lines.append(f"{entry['rank']}. **{entry['name']}**（{entry['id']}）· "
                         f"推荐度 {entry['score']} · slots: {', '.join(entry['slots']) or '无'}")
            if entry["residual_warnings"]:
                lines.append(f"   - 残留告警：{' / '.join(entry['residual_warnings'])}")
        lines.append("")
    lines.append("## 已剔除的低分模板")
    for item in sorted(dropped, key=lambda x: (x["score"], x["id"])):
        lines.append(f"- {item['id']} · {item['name']} · 推荐度 {item['score']}")
    (out_dir / "清单.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if args.do_import:
        import resume_templates as store
        for item in dropped:
            store.delete(item["id"])
        for entry in manifest:
            raw = (ROOT / entry["output_file"]).read_bytes()
            store.save_docx({
                "id": entry["id"],
                "name": entry["name"][:60],
                "description": (f"{entry['category']} · 排名 {entry['rank']} · "
                                f"推荐度 {entry['score']} · {entry['style']}")[:200],
                "category": entry["category"],
                "rank": entry["rank"],
                "score": entry["score"],
                "enabled": True,
            }, raw)
        print(f"imported={len(manifest)} dropped={len(dropped)} store={store.ROOT}")

    warned = sum(1 for entry in manifest if entry["residual_warnings"])
    print(f"extracted={len(manifest)} dropped={len(dropped)} out={out_dir} residual_warnings={warned}")


if __name__ == "__main__":
    main()
