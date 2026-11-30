#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技能字段的最小公共闸门：清洗占位符 + 只从用户原文确定性回填技术栈。

规则刻意收窄：
1. 「... / …… / 无 / 暂无 / 未填写 / 纯标点 / 空白」一律不算技能；
2. 回填只允许出现在用户自己的经历 / 项目 / 简介原文里的明确技术名词；
3. 不读岗位、不读范式卡、不按 JD 补技能，不做任何推断或改写。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 全是占位语义的值，不能当技能。
PLACEHOLDERS = frozenset({
    "...", "……", "......", "无", "暂无", "未填写", "未填", "无相关技能",
    "-", "--", "—", "——", "n/a", "na", "none", "null", "待补充",
})
_PUNCT_ONLY = re.compile(r"^[\W_]+$", re.UNICODE)
_SPLIT = re.compile(r"[\n、，,；;]+")


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value).strip()


def _clean_item(item: Any) -> str:
    text = str(item or "").strip()
    if not text:
        return ""
    compact = _compact(text)
    if not compact or compact.lower() in PLACEHOLDERS:
        return ""
    if _PUNCT_ONLY.fullmatch(text) or _PUNCT_ONLY.fullmatch(compact):
        return ""
    return text


def clean_value(value: Any) -> str:
    """单值清洗：占位符 / 纯标点 / 空白一律收敛为空串。字段补齐闸门共用。"""
    return _clean_item(value)


# 导出前必须至少有一项真实内容；只按模板实际存在的槽位判定，不虚构必备字段。
CONTENT_FIELDS = ("summary", "education", "experiences", "skills", "projects", "certificates")


def normalize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """导出边界前的字段补齐：清洗每个槽位里的占位符，列表去空。

    只删无效值、不改字、不补字；身份字段（name / contact / target_role）原样保留。
    """
    out: dict[str, Any] = {}
    for key, value in (fields or {}).items():
        if isinstance(value, str):
            out[key] = clean_value(value)
        elif isinstance(value, (list, tuple, set)):
            out[key] = [clean for item in value
                        if (clean := clean_value(item))]
        else:
            out[key] = value
    return out


def missing_fields(fields: dict[str, Any], slots: Iterable[str] | None = None) -> list[str]:
    """返回内容全空的槽位名；内容槽位全空时返回全部，导出据此阻断。

    只报缺失，不替用户编造；传入 slots 时只检查模板里真实存在的槽位。
    """
    keys = list(CONTENT_FIELDS)
    if slots is not None:
        present = set(slots)
        keys = [k for k in keys if k in present] or keys
    empty = [k for k in keys if not (fields or {}).get(k)]
    # 阻断看「用户提交的所有内容槽位」：只含单一槽位的模板不该把别的真实内容当不存在。
    # slots 只用来决定报错时提示哪些字段名。
    all_empty = all(not (fields or {}).get(k) for k in CONTENT_FIELDS)
    return empty if all_empty and empty else []


def normalize_skills(value: Any, *, as_list: bool = False):
    """去掉占位符 / 纯标点 / 空白，去重保序。

    value 可以是字符串（按常见分隔符拆条）或字符串列表；返回字符串（顿号连接）
    或列表。清洗后为空时返回 "" / []，让调用方隐藏「专业技能」章节。
    """
    raw_items = []
    if isinstance(value, (list, tuple, set)):
        for item in value:
            raw_items.extend(_SPLIT.split(str(item or "")))
    else:
        raw_items = _SPLIT.split(str(value or ""))
    items = [_clean_item(x) for x in raw_items]
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = _compact(item).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out if as_list else "、".join(out)


# 只识别「原文里确实出现」的技术名词。长词在前，避免 Git 抢掉 GitHub Actions。
# 这是白名单，不是推断：没列进去的词不会被补，岗位 JD 里的词不参与。
_TECH_WORDS: tuple[tuple[str, str], ...] = (
    ("GitHub Actions", r"GitHub\s*Actions"),
    ("SQL Server", r"SQL\s*Server"),
    ("SQL", r"\bSQL\b"),
    ("Spring Boot", r"Spring\s*Boot"),
    ("Power BI", r"Power\s*BI"),
    ("Node.js", r"Node(?:\.js)?"),
    ("RESTful API", r"RESTful\s*API"),
    ("JavaScript", r"JavaScript"),
    ("TypeScript", r"TypeScript"),
    ("PostgreSQL", r"PostgreSQL"),
    ("MongoDB", r"MongoDB"),
    ("Kubernetes", r"Kubernetes"),
    ("GitHub", r"GitHub"),
    ("Docker", r"Docker"),
    ("Express", r"Express"),
    ("Django", r"Django"),
    ("Flask", r"Flask"),
    ("FastAPI", r"FastAPI"),
    ("Spring", r"Spring"),
    ("React", r"React"),
    ("Vue", r"Vue"),
    ("Angular", r"Angular"),
    ("jQuery", r"jQuery"),
    ("MySQL", r"MySQL"),
    ("SQLite", r"SQLite"),
    ("Redis", r"Redis"),
    ("Oracle", r"Oracle"),
    ("HTML", r"HTML"),
    ("CSS", r"CSS"),
    ("Linux", r"Linux"),
    ("Python", r"Python"),
    ("Java", r"Java"),
    ("Scala", r"Scala"),
    ("Kotlin", r"Kotlin"),
    ("Swift", r"Swift"),
    ("Rust", r"Rust"),
    ("PHP", r"PHP"),
    ("Ruby", r"Ruby"),
    ("GraphQL", r"GraphQL"),
    ("WebSocket", r"WebSocket"),
    ("Nginx", r"Nginx"),
    ("Excel", r"Excel"),
    ("Git", r"Git"),
    ("JS", r"\bJS\b"),
    ("C++", r"C\+\+"),
    ("C#", r"C#"),
    ("Go", r"\bGo\b"),
    ("AWS", r"AWS"),
    ("Azure", r"Azure"),
    ("GCP", r"GCP"),
    ("前后端分离", r"前后端分离"),
    ("参数化查询", r"参数化查询"),
    ("回归测试", r"回归测试"),
    ("单元测试", r"单元测试"),
    ("微服务", r"微服务"),
)
_PATTERN = re.compile("|".join("(?P<t%d>%s)" % (i, p)
                                for i, (_name, p) in enumerate(_TECH_WORDS)), re.I)


# 解析会把技能归到粗粒度大类（如「SQL 与数据库」「机器学习 / 深度学习」）。
# 这些是类别名而非简历里真实出现的技术栈，导出 / 回填时一律剔除，只留重点具体名词。
def _is_category_name(name: str) -> bool:
    return ("与" in name or " / " in name or "/" in name) and name not in {
        n for n, _ in _TECH_WORDS
    }


def focus_skills(value: Any, *, limit: int = 16, as_list: bool = False):
    """收窄为重点技术名词：去掉泛化大类、去重保序、限量。

    只做筛选与限量，不改词、不推断、不按岗位补技能；大类被剔除后若全空，
    返回空串 / 空列表，由调用方决定隐藏章节或保留原文。
    """
    items = normalize_skills(value, as_list=True)
    kept = [x for x in items if not _is_category_name(x)][:max(0, limit)]
    return kept if as_list else "、".join(kept)


def resume_visible_skills(parsed: Any, sources: Any = None, *, limit: int = 16) -> str:
    """解析回显技能：模型给的具体名词 + 用户原文里明示的白名单技术名词。

    粗粒度大类由 focus_skills 剔除；原文只做白名单匹配，不读 JD、不推断、不改写，
    输出一行、去重、限量。用于「技能框解析后可见」但不把类别名塞给用户。
    """
    cap = max(0, limit)
    items = focus_skills(parsed, limit=cap, as_list=True)
    if sources is not None:
        for word in extract_tech_stack(sources):
            if word not in items:
                items.append(word)
            if len(items) >= cap:
                break
    return "、".join(items[:cap])


def _texts(value: Any) -> Iterable[str]:
    """只接收字符串 / 字符串容器；字典（岗位字段等）一律忽略，防止误读 JD。"""
    if isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, str):
        yield value


def extract_tech_stack(sources: Any) -> list[str]:
    """从用户原文里抽取明确出现的技术名词，按出现顺序返回，去重且不改词。

    只接受用户自己的经历 / 项目 / 简介文本；调用方负责不把 target_role / JD 传进来。
    """
    blob = "\n".join(_texts(sources))
    found: list[str] = []
    occupied: list[tuple[int, int]] = []
    for match in _PATTERN.finditer(blob):
        start, end = match.span()
        if any(start < stop and end > begin for begin, stop in occupied):
            continue
        index = next(i for i, name in enumerate(match.groupdict()) if match.group(name))
        found.append(_TECH_WORDS[index][0])
        occupied.append((start, end))
    seen: set[str] = set()
    return [x for x in found if not (x.lower() in seen or seen.add(x.lower()))]
