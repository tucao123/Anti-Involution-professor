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
        if token == "projects":
            rows: list[tuple[str, bool, bool, bool]] = []
            for item in items:
                parts = split_project_parts(item)
                if parts:
                    name, time, body = parts
                    title = name + ("\t" + time if time else "")
                    rows.append((title, True, False, bool(time)))
                    rows.append((body, False, True, False))
                else:
                    rows.append((item, False, True, False))
        else:
            rows = [(item, False, False, False) for item in items]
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
                 timed: bool, index: int) -> None:
            _fill_paragraph(target, {token: text}, bold=bold)
            if timed:
                _add_project_time_tab(doc, target)
            if body:
                _tighten_project_body(target)
            if token == "education" and index > 0:
                _style_education_body(target, index)
            if token == "experiences" and index > 0:
                _tighten_experience_body(target)
            if token == "certificates" and index > 0:
                _tighten_certificate_body(target)

        fill(paragraph, *rows[0], 0)
        for index, (clone, row) in enumerate(zip(clones, rows[1:]), start=1):
            fill(Paragraph(clone, paragraph._parent), *row, index)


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
