#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DOCX 模板：内存扫描占位符 + 内存填充，不写任何临时文件。

只做两件事：扫描模板里用到的 {{slot}}，把字段替换进模板副本。
Word 的段落样式、表格、页眉页脚由 python-docx 原样保留；跨 run 拆开的
{{name}} 先合并成一个段落文本再替换，替换文本落在该占位符起始的 run 上。
"""
from __future__ import annotations

import copy
import io
import re
import zipfile
from typing import Any, Iterator

from lxml import etree

TOKEN = re.compile(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}")
# 可展开成多段的字段：经历 / 项目 / 证书由解析直接给列表，教育 / 技能 / 简介
# 在导出边界按行拆分后转成列表（见 routers/resume_templates.py）。渲染引擎只认列表，
# 不塞任何业务拆分规则，保持通用。
LIST_FIELDS = frozenset({"experiences", "projects", "certificates",
                         "education", "skills", "summary"})
# 项目条目常见写法：「项目名：做了什么」。渲染时项目名单独一行并加粗，
# 正文另起一段，避免「项目名：内容」挤在同一行。
_PROJECT_SPLIT = re.compile(
    r"^\s*(?:(?:项目名称|项目)\s*[:：]\s*)?"
    r"(?P<name>[^:：\n]{1,40}?)\s*"
    r"(?P<sep>[:：]|——|\s+-\s+)\s*"
    r"(?P<body>.+?)\s*$", re.S)
# 「项目名 + 起止时间 + 正文」：日期区间里的连字符不是项目名分隔符，
# 否则开始时间会留在加粗项目名行、结束时间掉到正文行，看起来像时间被拆断/重复。
_TIME_RANGE_PROJECT = re.compile(
    r"^\s*(?P<name>[^:：\n]{1,40}?)\s*"
    r"(?P<time>\d{4}[年./-]\s*\d{1,2}月?\s*[-—~至]\s*\d{4}[年./-]\s*\d{1,2}月?)"
    r"\s+(?P<body>.+?)\s*$", re.S)
# 项目时间可能写成「2026年7月\n至今」「2026年10月 - 至今」「2023.09-2027.06」。
# 抽出后作为标题行右对齐的加粗字段，正文里不再重复出现。
_PROJECT_TIME = re.compile(
    r"\d{4}\s*(?:年|[./-])\s*\d{1,2}\s*月?"
    r"(?:\s*[-—~至到]?\s*(?:\d{4}\s*(?:年|[./-])\s*\d{1,2}\s*月?|至今|今))?")
# 时间连接符统一：原文可能写「2026年7月至今」「2026年10月 - 至今」
# 「2023.09~2027.06」「2026年7月至2026年8月」，渲染一律输出「起点 - 终点」。
_TIME_PARTS = re.compile(
    r"^(?P<start>\d{4}\s*(?:年|[./-])\s*\d{1,2}\s*月?)"
    r"(?:\s*[-—~至到]?\s*(?P<end>\d{4}\s*(?:年|[./-])\s*\d{1,2}\s*月?|至今|今))?$")
_BODY_MARKER = re.compile(r"(?:技术栈|项目简介|项目描述|核心职责|工作职责|岗位职责|职责)\s*[:：]")
# 技术栈列表统一用中文顿号「、」；遇到下一个正文边界就停，括号里的说明性逗号不算分隔符。
_STACK_BLOCK = re.compile(
    r"技术栈\s*[:：]\s*(?P<stack>.+?)\s*"
    r"(?=(?:项目简介|项目描述|项目概述|核心职责|工作职责|岗位职责|职责)\s*[:：]|$)", re.S)
# 项目正文的语义段标签：「技术栈 / 项目简介 / 核心职责」等，另起一段。
_BODY_SECTION = re.compile(
    r"(技术栈|项目简介|项目描述|项目概述|工作内容|核心职责|工作职责|岗位职责|职责)\s*[:：]")
# 职责编号条目：「1、做了什么」「2. 负责什么」（顿号 / 全角点，排除小数）。
_BODY_ITEM = re.compile(r"(?:(?<=\s)|^)(\d{1,2})\s*[、．](?!\d)")


class DocxUnavailable(RuntimeError):
    """缺少 python-docx 或输入不是合法 DOCX。"""


def _document_cls():
    try:
        from docx import Document
    except ImportError:
        raise DocxUnavailable("DOCX_DEPENDENCY_MISSING") from None
    return Document


def available() -> bool:
    try:
        _document_cls()
        return True
    except DocxUnavailable:
        return False


def _open(raw: bytes):
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise DocxUnavailable("DOCX_EMPTY")
    try:
        return _document_cls()(io.BytesIO(raw))
    except Exception:
        raise DocxUnavailable("DOCX_INVALID") from None


def _flatten_columns(doc: Any) -> None:
    """把模板里的多栏分节收敛成单栏，避免列表字段溢出到右侧栏。

    简历模板的连续分节常用于装饰排版；一旦列表字段有几条，Word 会把超出
    首栏的项塞进第二栏，看起来像字段跑到标题右边。这里只删 w:cols，
    保留节本身的页面尺寸/页边距/页眉页脚，不动任何组件。
    """
    try:
        from docx.oxml.ns import qn
    except ImportError:
        return
    for section in doc.element.iter(qn("w:sectPr")):
        cols = section.find(qn("w:cols"))
        if cols is None:
            continue
        try:
            count = int(cols.get(qn("w:num")) or "1")
        except (TypeError, ValueError):
            count = 1
        if count > 1:
            section.remove(cols)


def _iter_paragraphs(container: Any) -> Iterator[Any]:
    """段落包含表格单元格与嵌套表格；页眉页脚也走同一遍历。"""
    for paragraph in getattr(container, "paragraphs", []):
        yield paragraph
    for table in getattr(container, "tables", []):
        for row in table.rows:
            for cell in row.cells:
                yield from _iter_paragraphs(cell)


def _textbox_paragraphs(doc: Any) -> Iterator[Any]:
    """VML / DrawingML 文本框内的段落（个人信息框等）也要能被扫描与填充。"""
    from docx.text.paragraph import Paragraph

    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    seen: set[Any] = set()
    parts = [doc]
    for section in doc.sections:
        parts.extend((section.header, section.footer))
    for part in parts:
        root = getattr(part, "element", None)
        if root is None:
            continue
        for box in root.iter(ns + "txbxContent"):
            for element in box.iter(ns + "p"):
                if element not in seen:
                    seen.add(element)
                    yield Paragraph(element, part)


def _paragraphs(doc: Any) -> Iterator[Any]:
    parts = [doc]
    for section in doc.sections:
        parts.extend((section.header, section.footer))
    for part in parts:
        yield from _iter_paragraphs(part)
    yield from _textbox_paragraphs(doc)


def scan(raw: bytes) -> list[str]:
    """返回模板中出现的占位符字段名（去重、保持出现顺序）。"""
    doc = _open(raw)
    found: list[str] = []
    for paragraph in _paragraphs(doc):
        found.extend(TOKEN.findall("".join(run.text for run in paragraph.runs)))
    return list(dict.fromkeys(found))


def has_external_refs(raw: bytes) -> bool:
    """拒绝模板里的外链资源（Word 默认 schema 命名空间不算外链资源）。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for name in archive.namelist():
                if name.endswith(".rels") and b'TargetMode="External"' in archive.read(name):
                    return True
    except Exception:
        return True  # 无法判定时 fail-closed
    return False


def _value(fields: dict[str, Any], key: str) -> str:
    raw = fields.get(key, "")
    if key in LIST_FIELDS and isinstance(raw, (list, tuple)):
        return "\n".join(str(item).strip() for item in raw if str(item).strip())
    return str(raw or "")


def _normalize_project_time(raw: str) -> str:
    """统一项目时间连接符：只规范化中间符号，日期写法保留原文。"""
    text = re.sub(r"\s+", " ", raw).strip()
    match = _TIME_PARTS.fullmatch(text)
    if not match:
        return text
    start = re.sub(r"\s+", " ", match.group("start")).strip()
    end = match.group("end")
    if not end:
        return start
    end = "至今" if end == "今" else re.sub(r"\s+", " ", end).strip()
    return start + " - " + end


def _normalize_stack_separators(body: str) -> str:
    """技术栈条目统一用中文顿号「、」隔开；括号内的逗号保留原文。"""
    def replace(match: Any) -> str:
        stack = match.group("stack")
        result: list[str] = []
        depth = 0
        index = 0
        while index < len(stack):
            char = stack[index]
            if char in "（(":
                depth += 1
            elif char in "）)" and depth:
                depth -= 1
            if depth == 0 and char in ",，、;；":
                if result and result[-1] != "、":
                    result.append("、")
                index += 1
                while index < len(stack) and stack[index] == " ":
                    index += 1
                continue
            result.append(char)
            index += 1
        cleaned = re.sub(r"、{2,}", "、", "".join(result).strip(" 、"))
        # 正则吞掉了与下一个正文边界之间的空格，补一个回来避免粘连。
        tail = " " if match.group(0) and match.group(0)[-1].isspace() else ""
        return "技术栈：" + cleaned + tail

    return _STACK_BLOCK.sub(replace, body)


def split_project_parts(value: Any) -> tuple[str, str, str] | None:
    """把项目条目拆成「项目名 / 时间 / 正文」；时间可为空。"""
    text = str(value or "").strip()
    if not text:
        return None
    time = ""
    found = _PROJECT_TIME.search(text)
    if found:
        time = _normalize_project_time(found.group())
        text = re.sub(r"\s+", " ", text[:found.start()] + " " + text[found.end():]).strip()

    name = body = ""
    marker = _BODY_MARKER.search(text)
    if marker:
        # 「技术栈：/项目简介：」是正文边界，不能并进项目名。
        # 「独立开发 / 负责人」这类角色词属于标题，留在项目名里不往正文塞。
        name = text[:marker.start()].strip(" \t-—:：")
        body = text[marker.start():].strip()
    else:
        timed = _TIME_RANGE_PROJECT.match(text)
        if timed:
            name = timed.group("name").strip(" \t-—:：")
            body = timed.group("body").strip()
        else:
            match = _PROJECT_SPLIT.match(text)
            if match:
                name = match.group("name").strip(" \t-—:：")
                body = match.group("body").strip()
    if not name or not body or len(name) > 40:
        return None
    if re.search(r"[。！？；;，,]$", name):
        return None
    return name, time, _normalize_stack_separators(body)


def _split_project(value: Any) -> tuple[str, str] | None:
    """兼容旧调用：返回「项目名（含时间）/ 正文」。渲染用 split_project_parts。"""
    parts = split_project_parts(value)
    if not parts:
        return None
    name, time, body = parts
    return (name + " " + time if time else name), body


def split_project_body(body: str) -> list[tuple[str, bool]]:
    """把项目正文按通用语义标记拆成多段，返回 ``(文本, 是否编号条目)``。

    规则对所有项目的正文一视同仁，不针对某份简历的具体字段：
      - 「技术栈：/ 项目简介：/ 核心职责：」等标签 → 各自另起一段；
      - 一段里出现 2 个以上「1、2、3、」编号 → 每条职责独立成段并标记缩进；
      - 没有语义标记的简单描述 → 保持单段，兼容原有排版。
    """
    text = str(body or "").strip()
    if not text:
        return []
    marks = list(_BODY_SECTION.finditer(text))
    chunks: list[tuple[str, str]] = []  # (正文, 标签前缀)
    if marks:
        for index, mark in enumerate(marks):
            start = mark.end()
            end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
            chunks.append((text[start:end].strip(), mark.group(0)))
    else:
        chunks.append((text, ""))

    result: list[tuple[str, bool]] = []
    for chunk, label in chunks:
        items = list(_BODY_ITEM.finditer(chunk))
        if len(items) >= 2:
            # 标签自己的引导语（编号前的文字）单独成段，例如「核心职责：」
            lead = chunk[:items[0].start()].strip()
            if lead:
                result.append((label + lead, False))
            for item_index, item in enumerate(items):
                end = items[item_index + 1].start() if item_index + 1 < len(items) else len(chunk)
                result.append((chunk[item.start():end].strip(), True))
        elif chunk:
            result.append((label + chunk, False))
    return result or [(text, False)]


def set_run_text(run: Any, text: str) -> None:
    """只替换 run 内的 w:t 文本，保留同 run 的 VML / DrawingML 版式组件。

    python-docx 的 ``run.text = ...`` 会清空整个 run 的子节点，连带删掉
    ``<w:pict>`` / ``<w:drawing>`` 里的分隔线、装饰图。模板填充必须走这里。
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    element = getattr(run, "_r", None)
    if element is None:
        run.text = text
        return
    nodes = element.findall(qn("w:t"))
    if not nodes:
        node = OxmlElement("w:t")
        rpr = element.find(qn("w:rPr"))
        if rpr is not None:
            rpr.addnext(node)
        else:
            element.insert(0, node)
        nodes = [node]
    value = "" if text is None else str(text)
    nodes[0].text = value
    space_key = "{http://www.w3.org/XML/1998/namespace}space"
    if value != value.strip():
        nodes[0].set(space_key, "preserve")
    else:
        nodes[0].attrib.pop(space_key, None)
    for extra in nodes[1:]:
        element.remove(extra)


def _fill_paragraph(paragraph: Any, fields: dict[str, Any], *, bold: bool = False) -> None:
    """只替换占位符涉及的 run，保留同段其它 run 的字体 / 字号 / 加粗。

    顶部标题这类混合格式段落（28pt 加粗中文 + 14pt 岗位 + 16.5pt 加粗英文）
    不能把整段文字塞回占位符 run，否则「个人简历 / PERSONAL RESUME」会一起
    掉成岗位字段的普通字体。跨 run 拆开的占位符仍合并到起始 run 填充。
    """
    runs = list(paragraph.runs)
    if not runs:
        return
    merged = "".join(run.text for run in runs)
    matches = list(TOKEN.finditer(merged))
    if not matches:
        return
    spans = []
    pos = 0
    for run in runs:
        spans.append((pos, pos + len(run.text)))
        pos += len(run.text)
    from docx.oxml.ns import qn

    def latin_only(run: Any) -> bool:
        rpr = run._r.rPr
        fonts = rpr.rFonts if rpr is not None else None
        if fonts is None:
            return True
        east = fonts.get(qn("w:eastAsia"))
        return not east or east in ("Times New Roman", "Arial")

    for match in reversed(matches):
        involved = [i for i, (start, end) in enumerate(spans)
                    if start < match.end() and end > match.start()]
        if not involved:
            continue
        first = involved[0]
        local_start = match.start() - spans[first][0]
        local_end = match.end() - spans[first][0]
        combined = "".join(runs[i].text for i in involved)
        value = _value(fields, match.group(1))
        replaced = combined[:local_start] + value + combined[local_end:]
        carrier = runs[first]
        if re.search(r"[\u4e00-\u9fff]", replaced) and latin_only(carrier):
            donor = next((run for run in runs[first + 1:]
                          if run.text.strip() and not latin_only(run)), None)
            if donor is not None:
                parent = carrier._r.get_or_add_rPr().getparent()
                parent.replace(carrier._r.rPr, copy.deepcopy(donor._r.rPr))
        if bold:
            carrier.font.bold = True
        set_run_text(carrier, replaced)
        for index in involved[1:]:
            set_run_text(runs[index], "")


def _tighten_project_body(paragraph: Any) -> None:
    """模仿原件排版：项目正文段紧跟加粗项目名，不留模板默认的大段前间距。"""
    from docx.shared import Cm
    paragraph.paragraph_format.space_before = Cm(0.175)
    paragraph.paragraph_format.space_after = Cm(0)


def _indent_project_item(paragraph: Any) -> None:
    """编号职责条目：标准悬挂缩进——编号与正文左对齐，换行文字缩进。

    以段落继承模板的左缩进为基准，绝不硬编码绝对值：否则编号首行会被推到
    页边距外被裁掉（只剩顿号）、整段还会比项目名/技术栈靠左，看起来没对齐。
    """
    from docx.shared import Pt
    fmt = paragraph.paragraph_format
    base = fmt.left_indent.pt if fmt.left_indent is not None else 0.0
    hang = 14.0
    fmt.left_indent = Pt(base + hang)
    fmt.first_line_indent = Pt(-hang)


def _add_project_time_tab(doc: Any, paragraph: Any) -> None:
    """给项目标题行加右对齐制表位，让时间与小标题同行右对齐。"""
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.shared import Cm
    section = doc.sections[0]
    right_indent = paragraph.paragraph_format.right_indent
    right = right_indent.cm if right_indent is not None else 0
    position = section.page_width - section.left_margin - section.right_margin
    paragraph.paragraph_format.tab_stops.add_tab_stop(
        position - Cm(right), WD_TAB_ALIGNMENT.RIGHT)


def _hide_paragraph(paragraph: Any) -> None:
    """把空章节的标题 / 占位符段落设为隐藏文字：Word 里不可见，段落结构保留。"""
    for run in paragraph.runs:
        run.font.hidden = True


def hide_empty_sections(doc: Any, fields: dict[str, Any]) -> None:
    """字段为空时隐藏对应章节：文字设为隐藏，表格黑块标题整块移除。

    只处理正文：顶部信息表里的基本信息始终显示。标题识别用「占位符段落
    之前最近的一行短中文」，不依赖硬编码章节名，适配管理员替换的新模板。
    标题可能已表格化（blue_photo_free 的黑块标题），因此按正文块而非只按
    段落倒查；表格标题与它前面的空距段落一起隐藏。
    """
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    def block_text(element: Any) -> str:
        return "".join(node.text or "" for node in element.iter(qn("w:t")))

    def hide_block(element: Any) -> None:
        parent = element.getparent()
        # 表格标题的黑底是单元格底纹，单靠 w:vanish 只会藏字、留下空黑块；
        # 空章节直接把标题表格和它前面的空距段落从正文移除。
        if element.tag == qn("w:tbl") and any(
                node.get(qn("w:fill")) == "1E1E1E"
                for node in element.iter(qn("w:shd"))):
            if parent is not None:
                parent.remove(element)
            return
        if element.tag == qn("w:p"):
            if not block_text(element).strip():
                if parent is not None:
                    parent.remove(element)
                return
            _hide_paragraph(Paragraph(element, doc))
            return
        for run in element.iter(qn("w:r")):
            rpr = run.find(qn("w:rPr"))
            if rpr is None:
                rpr = etree.SubElement(run, qn("w:rPr"))
            if rpr.find(qn("w:vanish")) is None:
                rpr.append(etree.Element(qn("w:vanish")))

    blocks = [element for element in doc.element.body.iterchildren()
              if element.tag in (qn("w:p"), qn("w:tbl"))]
    for index, block in enumerate(blocks):
        if block.tag != qn("w:p"):
            continue
        tokens = TOKEN.findall(block_text(block))
        if len(tokens) != 1 or _value(fields, tokens[0]).strip():
            continue
        hide_block(block)
        for previous_index in range(index - 1, -1, -1):
            previous = blocks[previous_index]
            title = block_text(previous).strip()
            if not title:
                # 表格标题前的空距段落与标题一起消失，不留一块空白。
                hide_block(previous)
                continue
            if TOKEN.search(title):
                break
            # 段落标题用「中文\tEnglish」的短中文判定；表格标题没有制表符，
            # 改为认黑底单元格，避免把「中文标题 + 英文副标题」整串当正文放过。
            is_title_table = (
                previous.tag == qn("w:tbl") and
                any(node.get(qn("w:fill")) == "1E1E1E"
                    for node in previous.iter(qn("w:shd")))
            )
            if is_title_table or len(title.split("\t", 1)[0].strip()) <= 12:
                hide_block(previous)
                if previous_index > 0 and not block_text(blocks[previous_index - 1]).strip():
                    hide_block(blocks[previous_index - 1])
            break


def _style_education_body(paragraph: Any, index: int) -> None:
    """教育后续行按原件：11pt 常规、段前收紧，只有首行是加粗的 13pt 分列。"""
    from docx.shared import Cm, Pt

    for run in paragraph.runs:
        if run.text.strip():
            run.font.size = Pt(11)
            run.font.bold = False
    paragraph.paragraph_format.space_before = Cm(0.402 if index == 1 else 0)


def _tighten_experience_body(paragraph: Any) -> None:
    """校园经历第二条起按原件：段前间距收紧，不再每条都留大空档。"""
    from docx.shared import Cm

    paragraph.paragraph_format.space_before = Cm(0)


def _tighten_certificate_body(paragraph: Any) -> None:
    """荣誉证书第二行起挨近上一条，保持列表紧凑。"""
    from docx.shared import Cm

    paragraph.paragraph_format.space_before = Cm(0)


def _expand_list_fields(doc: Any, fields: dict[str, Any]) -> None:
    """列表占位符：复制该段落 N 次，每条独立成段并继承原样式。

    只处理正文里「整段仅一个列表占位符」的段落；页眉页脚与其他占位符不走展开。
    项目条目模仿原件：加粗项目名单独一段，正文另起一段且段前间距收紧；
    教育首行保留原版加粗分列、校园经历次条收紧段前；无法拆分的条目按正文处理。
    空列表交给常规替换与 hide_empty_sections。
    """
    from docx.text.paragraph import Paragraph

    for paragraph in list(doc.paragraphs):
        merged = "".join(run.text for run in paragraph.runs).strip()
        match = TOKEN.fullmatch(merged)
        if not match or match.group(1) not in LIST_FIELDS:
            continue
        token = match.group(1)
        value = fields.get(token)
        if not isinstance(value, (list, tuple)):
            continue
        items = [str(item).strip() for item in value if str(item).strip()]
        # rows 元素：(文本, 加粗, 正文样式, 带右对齐时间, 编号缩进)
        if token == "projects":
            rows: list[tuple[str, bool, bool, bool, bool]] = []
            for item in items:
                parts = split_project_parts(item)
                if parts:
                    name, time, body = parts
                    title = name + ("\t" + time if time else "")
                    rows.append((title, True, False, bool(time), False))
                    # 正文按通用语义标记拆段：技术栈 / 项目简介 / 编号职责各自成行。
                    for seg_text, is_item in split_project_body(body):
                        rows.append((seg_text, False, True, False, is_item))
                else:
                    rows.append((item, False, True, False, False))
        else:
            rows = [(item, False, False, False, False) for item in items]
        if not rows or (token != "projects" and len(rows) <= 1):
            continue
        element = paragraph._p
        # 先把带占位符的原段深拷贝 N-1 份并尾插，保留段落 / run 样式；再逐段填单值。
        clones = []
        anchor = element
        for _ in rows[1:]:
            clone = copy.deepcopy(element)
            # 列表只复制文本与段落样式；锚在原段的组件（分隔线 / 装饰图）只留一份。
            from docx.oxml.ns import qn
            for tag in ("pict", "drawing", "object"):
                for node in list(clone.iter(qn("w:" + tag))):
                    parent = node.getparent()
                    if parent is not None:
                        parent.remove(node)
            anchor.addnext(clone)
            anchor = clone
            clones.append(clone)

        def fill(target: Any, text: str, bold: bool, body: bool,
                 timed: bool, indent: bool, index: int) -> None:
            _fill_paragraph(target, {token: text}, bold=bold)
            if timed:
                _add_project_time_tab(doc, target)
            if body:
                _tighten_project_body(target)
            if indent:
                _indent_project_item(target)
            if token == "education" and index > 0:
                _style_education_body(target, index)
            if token == "experiences" and index > 0:
                _tighten_experience_body(target)
            if token == "certificates" and index > 0:
                _tighten_certificate_body(target)

        fill(paragraph, *rows[0], 0)
        for index, (clone, row) in enumerate(zip(clones, rows[1:]), start=1):
            fill(Paragraph(clone, paragraph._parent), *row, index)


# 字体约束：中文黑体、西文 Times New Roman。字号统一口径——
# 章节卡片中文 15pt / 英文 12pt（模板自带），正文 11pt，行标题 12pt 加粗。
# 补章复刻的正文也按此约束，避免落回模板分隔线 run 的 Times New Roman 12pt。
_BODY_EAST_FONT = "SimHei"
_BODY_LATIN_FONT = "Times New Roman"
_BODY_SIZE_PT = 11
_LINE_TITLE_SIZE_PT = 12


def _style_body_run(run: Any, *, size: float = _BODY_SIZE_PT,
                    bold: bool = False) -> None:
    """给正文 run 统一字体/字号/字重，只动 rPr 不动版式组件。

    同时接受 python-docx 的 Run 对象与裸 w:r 元素（补章里 deepcopy 的是元素）。
    """
    from docx.oxml.ns import qn

    element = getattr(run, "_r", None)
    if element is None and getattr(run, "tag", None) == qn("w:r"):
        element = run
    if element is None:
        return
    rpr = element.find(qn("w:rPr"))
    if rpr is None:
        from docx.oxml import OxmlElement
        rpr = OxmlElement("w:rPr")
        element.insert(0, rpr)
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        from docx.oxml import OxmlElement
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    fonts.set(qn("w:eastAsia"), _BODY_EAST_FONT)
    fonts.set(qn("w:ascii"), _BODY_LATIN_FONT)
    fonts.set(qn("w:hAnsi"), _BODY_LATIN_FONT)
    fonts.set(qn("w:cs"), _BODY_LATIN_FONT)
    # 半点单位：python-docx 的 Pt 走 w:sz(val=pt*2)；这里直接落 XML，兼容元素入参。
    half_points = str(int(round(float(size) * 2)))
    for tag in ("w:sz", "w:szCs"):
        node = rpr.find(qn(tag))
        if node is None:
            from docx.oxml import OxmlElement
            node = OxmlElement(tag)
            rpr.append(node)
        node.set(qn("w:val"), half_points)
    for tag in ("w:b", "w:bCs"):
        node = rpr.find(qn(tag))
        if bold and node is None:
            from docx.oxml import OxmlElement
            rpr.append(OxmlElement(tag))
        elif not bold and node is not None:
            rpr.remove(node)


# 内容章节：模板没有对应槽位、但用户确实填了内容时，由导出引擎统一补到文末。
# 这是「缺槽位不丢内容」的通用保真，不依赖管理员是否在模板里放过 {{slot}}。
APPENDIX_SECTIONS = (
    ("summary", "个人概述"),
    ("skills", "专业技能"),
    ("education", "教育背景"),
    ("experiences", "工作 / 实习经历"),
    ("projects", "项目经历"),
    ("certificates", "荣誉证书"),
)
# 补章标题的英文副标题：与中文一起复刻模板的「黑底中文 + 右对齐英文」卡片。
_SECTION_EN = {
    "个人概述": "Self-evaluation",
    "专业技能": "Professional skills",
    "教育背景": "Educational background",
    "工作 / 实习经历": "Work experience",
    "项目经历": "Project experience",
    "荣誉证书": "Certificate",
}
# 技能按「掌握X：…。」的类别切成一条一段，跟参考简历的分层写法一致；
# 其他字段保持「一项一段」，不额外拆句。
_SKILL_SPLIT = re.compile(r"(?<=。)(?=\S)|(?<=；)(?=掌握)")


def _section_body_lines(label: str, items: list[str]) -> list[str]:
    text = "\n".join(items)
    if label == "专业技能":
        parts = [part.strip() for part in _SKILL_SPLIT.split(text) if part.strip()]
        return parts or [text]
    return items


def _append_as_cards(doc: Any, additions: list[tuple[str, list[str]]]) -> bool:
    """模板用黑底标题卡片分章时，复刻卡片样式并把补章插到教育背景之后。

    返回 False 表示模板没有可复刻的标题卡片（如纯文本测试模板），调用方
    退回文末裸追加。卡片直接 deepcopy 教育背景那张表，只替换两段标题文字，
    字体/底色/边框/缩进全部继承；正文段落克隆教育内容段并剥掉分隔线组件，
    避免组件计数闸门误判。插入点是「教育章节末尾」，即教育标题卡片之后、
    下一张标题卡片之前。
    """
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def block_text(element: Any) -> str:
        return "".join(node.text or "" for node in element.iter(qn("w:t")))

    def is_title_table(element: Any) -> bool:
        return (element.tag == qn("w:tbl") and any(
            node.get(qn("w:fill")) == "1E1E1E"
            for node in element.iter(qn("w:shd"))))

    body = doc.element.body
    blocks = [element for element in body.iterchildren()
              if element.tag in (qn("w:p"), qn("w:tbl"))]
    titles = [block for block in blocks if is_title_table(block)]
    if not titles:
        return False
    # 教育背景是通用锚点：认中英文标题，认不出就用第一张标题卡片。
    edu = next((block for block in titles
                if "教育" in block_text(block) or "Education" in block_text(block)),
               titles[0])
    edu_index = blocks.index(edu)
    sample = None
    insert_before = None
    for block in blocks[edu_index + 1:]:
        if is_title_table(block):
            insert_before = block
            break
        if sample is None and block.tag == qn("w:p") and block_text(block).strip():
            sample = block

    def make_card(zh: str, en: str) -> Any:
        card = copy.deepcopy(edu)
        nodes = list(card.iter(qn("w:t")))
        if nodes:
            nodes[0].text = zh
        if len(nodes) >= 2:
            nodes[1].text = en
        return card

    def make_body(text: str, *, keep_line: bool = False) -> Any:
        if sample is not None:
            para = copy.deepcopy(sample)
            # 本章第一条正文保留模板下滑线（pict），但剥掉复制来的 v:shape id：
            # deepcopy 会让 id（如 WS_Shape_8）重复，组件签名与模板原件不一致；
            # 去掉 id 后仍是有效的 VML 形状，渲染出横线，vet:shape 序列却不会新增重复项。
            # 其余条目连 pict 一起剥掉，避免一条技能一行横线。
            for tag in ("pict", "drawing", "object"):
                for node in list(para.iter(qn("w:" + tag))):
                    if keep_line:
                        for shape in list(node.iter()):
                            if shape.tag.endswith("}shape") or shape.tag == "shape":
                                if "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id" in shape.attrib:
                                    del shape.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]
                                if "id" in shape.attrib:
                                    del shape.attrib["id"]
                        continue
                    parent = node.getparent()
                    if parent is not None:
                        parent.remove(node)
            nodes = list(para.iter(qn("w:t")))
            # 模板正文段第一个 run 是「空文字 + pict 下滑线」（Times New Roman），
            # 第二个 run 才是黑体文字。文字必须落在黑体 run 上，否则字体/字号错乱。
            carrier = nodes[1] if len(nodes) >= 2 else (nodes[0] if nodes else None)
            for index, node in enumerate(nodes):
                node.text = text if node is carrier else ""
            if carrier is not None:
                _style_body_run(carrier.getparent(), size=11, bold=False)
            return para
        para = OxmlElement("w:p")
        run = OxmlElement("w:r")
        node = OxmlElement("w:t")
        node.text = text
        run.append(node)
        para.append(run)
        _style_body_run(run, size=11, bold=False)
        return para

    def make_blank() -> Any:
        """章节标题前的空行段：复用模板已有空段（保留其段前距），否则造一个。"""
        for block in blocks:
            if (block.tag == qn("w:p") and not block_text(block).strip()
                    and any(node.get(qn("w:spacing")) is not None
                            for node in block.iter(qn("w:pPr")))):
                clone = copy.deepcopy(block)
                for tag in ("pict", "drawing", "object"):
                    for node in list(clone.iter(qn("w:" + tag))):
                        parent = node.getparent()
                        if parent is not None:
                            parent.remove(node)
                return clone
        blank = OxmlElement("w:p")
        ppr = OxmlElement("w:pPr")
        spacing = OxmlElement("w:spacing")
        spacing.set(qn("w:before"), "340")  # 约 17pt，和模板章节空行一致
        ppr.append(spacing)
        blank.append(ppr)
        return blank

    for label, items in additions:
        lines = _section_body_lines(label, items)
        # 卡片前复用模板自带的章节间空行；卡片组末尾补一个空行，保证下一张
        # 标题卡片与本卡片正文之间也隔一行（用户：每个大标题之间都隔一行）。
        pieces = [make_card(label, _SECTION_EN.get(label, "")),
                  *[make_body(line, keep_line=(index == 0))
                    for index, line in enumerate(lines)],
                  make_blank()]
        for piece in pieces:
            if insert_before is not None:
                insert_before.addprevious(piece)
            else:
                body.append(piece)
    return True


def append_missing_sections(raw: bytes, fields: dict[str, Any],
                            slots: set[str]) -> bytes:
    """把模板没有槽位、但用户真的填了内容的章节补进模板。

    模板已有槽位的章节走原排版，绝不重复；只补真实非空的内容。有黑底标题
    卡片的模板复刻卡片并插到教育背景之后；纯文本模板退回文末追加。技能
    字段请传未 focus 之前的完整串，避免分层描述被砍成碎片。
    """
    additions: list[tuple[str, list[str]]] = []
    for key, label in APPENDIX_SECTIONS:
        if key in slots:
            continue
        value = fields.get(key)
        if isinstance(value, (list, tuple)):
            items = [str(x).strip() for x in value if str(x).strip()]
        else:
            text = str(value or "").strip()
            items = [text] if text else []
        if items:
            additions.append((label, items))
    if not additions:
        return raw
    doc = _open(raw)
    if not _append_as_cards(doc, additions):
        for label, items in additions:
            heading = doc.add_paragraph()
            run = heading.add_run(label)
            run.bold = True
            for item in items:
                doc.add_paragraph(item)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def unify_typography(raw: bytes) -> bytes:
    """统一导出正文字体/字号，不动章节卡片标题与顶部大标题。

    口径：中文黑体、西文 Times New Roman；正文 11pt、加粗行标题 12pt。
    只处理正文段落里字号落在 10.5–13.5pt 的 run（即正文与行标题区间），
    黑底标题表格、顶部 15pt 以上的大标题一律保留模板原样。这样项目名
    加粗后自动 12pt、正文统一 11pt，技能段也不会再掉回 Times New Roman。
    """
    from docx.oxml.ns import qn

    doc = _open(raw)
    for paragraph in doc.paragraphs:
        # 跳过表格单元格里的段落（章节卡片标题在表格里）
        if paragraph._p.getparent().tag == qn("w:tc"):
            continue
        for run in paragraph.runs:
            element = run._r
            if not any((node.text or "").strip() for node in element.iter(qn("w:t"))):
                continue  # 空 run（分隔线 / 制表位）不动，保留版式组件
            rpr = element.find(qn("w:rPr"))
            size_node = rpr.find(qn("w:sz")) if rpr is not None else None
            if size_node is None:
                continue
            try:
                point = int(size_node.get(qn("w:val"))) / 2
            except (TypeError, ValueError):
                continue
            if not (10.5 <= point <= 13.5):
                continue  # 大标题 / 章节卡片标题区间，保留原样
            bold = rpr.find(qn("w:b")) is not None and \
                rpr.find(qn("w:b")).get(qn("w:val"), "1") not in ("0", "false")
            _style_body_run(element,
                            size=_LINE_TITLE_SIZE_PT if bold else _BODY_SIZE_PT,
                            bold=bold)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def component_counts(raw: bytes) -> dict[str, int]:
    """统计模板里的版式组件：导出后逐项比对，少一个就 fail-closed。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", "ignore")
    except Exception:
        return {}
    return {"pict": xml.count("<w:pict"), "drawing": xml.count("<w:drawing"),
            "shape": xml.count("<v:shape"), "imagedata": xml.count("<v:imagedata"),
            "blip": xml.count("<a:blip")}


def render(raw: bytes, fields: dict[str, Any], *, hide_empty: bool = False) -> bytes:
    """在内存里填充模板并返回 DOCX 字节；不落盘、不外发。"""
    doc = _open(raw)
    # 先收掉多栏分节，再展开列表；否则列表项会被 Word 挤进右侧栏。
    _flatten_columns(doc)
    # 展开必须在隐藏判定之前：填充后占位符消失，无法再判定空章节。
    _expand_list_fields(doc, fields or {})
    # 按剩余占位符判定章节是否为空并隐藏标题。
    if hide_empty:
        hide_empty_sections(doc, fields or {})
    for paragraph in _paragraphs(doc):
        _fill_paragraph(paragraph, fields or {})
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
