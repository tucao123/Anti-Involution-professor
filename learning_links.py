#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技术栈 → 官方文档首页的固定查表。模型不得生成 URL，未命中一律留空。"""
from __future__ import annotations

import re
from typing import Any

# 只收官方文档 / 官方开发者中心；一个技术项一个入口，避免模型编造具体课程链接。
LINKS = {
    # 语言与基础
    "python": "https://docs.python.org/zh-cn/3/",
    "javascript": "https://developer.mozilla.org/zh-CN/docs/Web/JavaScript",
    "typescript": "https://www.typescriptlang.org/docs/",
    "java": "https://docs.oracle.com/javase/tutorial/",
    "go": "https://go.dev/doc/",
    "rust": "https://doc.rust-lang.org/book/",
    "c++": "https://en.cppreference.com/w/cpp",
    "c#": "https://learn.microsoft.com/zh-cn/dotnet/csharp/",
    ".net": "https://learn.microsoft.com/zh-cn/dotnet/",
    "php": "https://www.php.net/manual/zh/",
    "kotlin": "https://kotlinlang.org/docs/",
    "swift": "https://developer.apple.com/documentation/swift",
    "r": "https://cran.r-project.org/doc/manuals/r-release/R-intro.html",
    "sql": "https://www.postgresql.org/docs/current/",
    "html": "https://developer.mozilla.org/zh-CN/docs/Web/HTML",
    "css": "https://developer.mozilla.org/zh-CN/docs/Web/CSS",
    # 前端
    "react": "https://react.dev/learn",
    "vue": "https://cn.vuejs.org/guide/introduction.html",
    "angular": "https://angular.dev/tutorials/learn-angular",
    "next.js": "https://nextjs.org/docs",
    "node.js": "https://nodejs.org/zh-cn/docs",
    "express": "https://expressjs.com/",
    "vite": "https://vite.dev/guide/",
    "webpack": "https://webpack.js.org/concepts/",
    "tailwind css": "https://tailwindcss.com/docs",
    "jquery": "https://api.jquery.com/",
    "svelte": "https://svelte.dev/docs/introduction",
    # 后端与框架
    "spring boot": "https://spring.io/guides",
    "django": "https://docs.djangoproject.com/",
    "flask": "https://flask.palletsprojects.com/",
    "gin": "https://gin-gonic.com/zh-cn/docs/",
    "laravel": "https://laravel.com/docs",
    "graphql": "https://graphql.org/learn/",
    "fastapi": "https://fastapi.tiangolo.com/zh/",
    # 数据库
    "mysql": "https://dev.mysql.com/doc/",
    "postgresql": "https://www.postgresql.org/docs/current/",
    "sqlite": "https://www.sqlite.org/docs.html",
    "mongodb": "https://www.mongodb.com/docs/manual/",
    "redis": "https://redis.io/docs/latest/",
    # 数据处理与分析
    "excel": "https://support.microsoft.com/zh-cn/excel",
    "power bi": "https://learn.microsoft.com/zh-cn/power-bi/",
    "tableau": "https://help.tableau.com/",
    "matlab": "https://www.mathworks.com/help/matlab/",
    "pandas": "https://pandas.pydata.org/docs/",
    "numpy": "https://numpy.org/doc/stable/",
    "scipy": "https://docs.scipy.org/doc/scipy/",
    "matplotlib": "https://matplotlib.org/stable/",
    "scikit-learn": "https://scikit-learn.org/stable/",
    "pytorch": "https://docs.pytorch.org/docs/stable/",
    "tensorflow": "https://www.tensorflow.org/api_docs",
    "keras": "https://keras.io/api/",
    "spark": "https://spark.apache.org/docs/latest/",
    "hadoop": "https://hadoop.apache.org/docs/stable/",
    "airflow": "https://airflow.apache.org/docs/apache-airflow/stable/",
    # 工具与工程
    "git": "https://git-scm.com/doc",
    "github": "https://docs.github.com/zh",
    "docker": "https://docs.docker.com/",
    "kubernetes": "https://kubernetes.io/zh-cn/docs/home/",
    "linux": "https://www.kernel.org/doc/",
    "bash": "https://www.gnu.org/software/bash/manual/",
    "nginx": "https://nginx.org/en/docs/",
    "postman": "https://learning.postman.com/docs/",
    "jenkins": "https://jenkins.io/doc/",
    "pytest": "https://docs.pytest.org/",
    "figma": "https://help.figma.com/hc/en-us",
    # 可观测性：组合写法由 ALIASES 归一到 Prometheus，不猜具体教程页
    "prometheus": "https://prometheus.io/docs/introduction/overview/",
    "grafana": "https://grafana.com/docs/",
    "opentelemetry": "https://opentelemetry.io/docs/",
    # 云与移动端
    "aws": "https://docs.aws.amazon.com/zh_cn/",
    "azure": "https://learn.microsoft.com/zh-cn/azure/",
    "android": "https://developer.android.com/docs",
    "flutter": "https://docs.flutter.dev/",
    "react native": "https://reactnative.dev/docs/getting-started",
    # 数据与工程高频补充（均为官方 developers / docs 首页，不指向具体教程）
    "kafka": "https://kafka.apache.org/documentation/",
    "rabbitmq": "https://www.rabbitmq.com/docs",
    "elasticsearch": "https://www.elastic.co/docs",
    "clickhouse": "https://clickhouse.com/docs",
    "hive": "https://cwiki.apache.org/confluence/display/Hive/Home",
    "dbt": "https://docs.getdbt.com/",
    "flink": "https://nightlies.apache.org/flink/flink-docs-stable/",
    "scala": "https://docs.scala-lang.org/",
    "julia": "https://docs.julialang.org/",
    "ruby": "https://docs.ruby-lang.org/",
    "swiftui": "https://developer.apple.com/documentation/swiftui",
    "asp.net": "https://learn.microsoft.com/zh-cn/aspnet/",
    "symfony": "https://symfony.com/doc/current/index.html",
    "drf": "https://www.django-rest-framework.org/",
    "sqlalchemy": "https://docs.sqlalchemy.org/",
    "celery": "https://docs.celeryq.dev/",
    "junit": "https://junit.org/junit5/docs/current/user-guide/",
    "maven": "https://maven.apache.org/guides/",
    "gradle": "https://docs.gradle.org/current/userguide/userguide.html",
    "terraform": "https://developer.hashicorp.com/terraform/docs",
    "ansible": "https://docs.ansible.com/",
    "github actions": "https://docs.github.com/zh/actions",
    "ci/cd": "https://docs.github.com/zh/actions",
    "selenium": "https://www.selenium.dev/documentation/",
    "playwright": "https://playwright.dev/",
    "swagger": "https://swagger.io/docs/",
    "openapi": "https://spec.openapis.org/oas/latest.html",
    "protobuf": "https://protobuf.dev/",
    "grpc": "https://grpc.io/docs/",
    "opengl": "https://www.khronos.org/opengl/wiki/Main_Page",
}

ALIASES = {
    "py": "python", "py3": "python", "python3": "python",
    "js": "javascript", "ts": "typescript", "nodejs": "node.js",
    "node": "node.js", "expressjs": "express", "reactjs": "react",
    "vuejs": "vue", "vue3": "vue", "nextjs": "next.js", "ng": "angular",
    "sklearn": "scikit-learn", "torch": "pytorch", "tf": "tensorflow",
    "pg": "postgresql", "postgres": "postgresql", "mssql": "sql",
    "cshop": "c#", "csharp": "c#", "dotnet": ".net", "golang": "go",
    "k8s": "kubernetes", "bi": "power bi", "powerbi": "power bi",
    "html5": "html", "css3": "css", "keras2": "keras",
    "rn": "react native", "aws s3": "aws", "pyspark": "spark",
    "prometheus+grafana": "prometheus", "otel": "opentelemetry",
    "restful api": "openapi", "rest api": "openapi", "open api": "openapi",
    "djangorestframework": "drf", "springcloud": "spring boot", "spring": "spring boot",
    "ci": "ci/cd", "cd": "ci/cd", "actions": "github actions",
    "es": "elasticsearch", "k8s dashboard": "kubernetes",
}

_SUFFIXES = ("从入门到精通", "官方文档", "入门教程", "基础教程", "实战教程",
             "基础", "入门", "教程", "实战", "指南")
_INDEX = {}


def _key(name: str) -> str:
    s = re.sub(r"[（(][^）)]*[）)]", "", str(name or "")).lower().strip()
    s = re.sub(r"[\s_\-]+", "", s)
    for suffix in _SUFFIXES:
        if s.endswith(suffix) and len(s) > len(suffix):
            s = s[:-len(suffix)]
            break
    s = ALIASES.get(s, s)
    return s.replace("-", "").replace(" ", "")


for _name, _url in LINKS.items():
    _INDEX[_key(_name)] = _url

# 别名也注册为可前缀匹配入口（如 springcloud → spring.io/guides），
# 否则「Spring Cloud 微服务」这类复合名认不出主技术。
for _alias, _target in ALIASES.items():
    _alias_url = _INDEX.get(_key(_target))
    if _alias_url:
        _INDEX.setdefault(_alias, _alias_url)

# 长 key 优先：复合名（如「Python 异步编程」「Spring Cloud 微服务」）先认出主技术，
# 只给该技术的官方入口，不生成新 URL。短 key 放后面避免 "java" 抢掉 "javascript"。
_ORDERED_KEYS = sorted((k for k in _INDEX if len(k) >= 3), key=len, reverse=True)

# 归一化 key → 展示名（回答扫描时用官方条目名，别名只参与匹配）
_TITLE = {}
for _name, _url in LINKS.items():
    _TITLE.setdefault(_key(_name), _name)


def link_for(name: str) -> str:
    """归一化后查表；复合名按最长主技术前缀匹配；未命中返回空串，绝不猜 URL。"""
    k = _key(name)
    if not k:
        return ""
    hit = _INDEX.get(k)
    if hit:
        return hit
    for key in _ORDERED_KEYS:
        if k.startswith(key):
            return _INDEX[key]
    return ""


def links_for(stacks: Any) -> list[dict[str, str]]:
    """批量查固定表：只认 LINKS 里的官方入口，未命中直接跳过，绝不生成 URL。

    stacks 接受字符串或 {"name":..., "why":...} 字典；按标题去重，保序。
    """
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in (stacks or []):
        name = item.get("name", "") if isinstance(item, dict) else item
        title = str(name or "").strip()[:80]
        url = link_for(title)
        if not url or url in seen:
            continue
        seen.add(url)
        why = str(item.get("why", ""))[:120] if isinstance(item, dict) else ""
        out.append({"title": title, "url": url, "why": why})
    return out[:12]


def links_in_text(text: str, limit: int = 8) -> list[dict[str, str]]:
    """从一段回答文本里扫出提到的技术名，只返回固定表命中的官方文档入口。

    用于「回答涉及技术点就给文档查询」：文档入口必须在回答生成后按 answer 文本补，
    检索阶段只按用户问题槽位查表是查不到的。长 key 优先，重叠区间只记一次，
    未命中一律不给，绝不生成 URL。
    """
    raw = str(text or "")
    if not raw:
        return []
    # 用与 _key 一致的归一：去括号内容 / 连字符 / 空格 / 括号，只保留可匹配串
    norm_parts: list[str] = []
    last = 0
    for m in re.finditer(r"[（(][^）)]*[）)]", raw):
        norm_parts.append(raw[last:m.start()])
        last = m.end()
    norm_parts.append(raw[last:])
    norm = re.sub(r"[\s_\-]+", "", "".join(norm_parts)).lower()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for key in _ORDERED_KEYS:
        idx = norm.find(key)
        if idx < 0:
            continue
        # 纯 ASCII key 要词边界，避免 java 命中 javascript、sql 命中 mysql 之类误报
        if re.fullmatch(r"[a-z0-9+#.]+", key):
            before = norm[idx - 1] if idx > 0 else ""
            after = norm[idx + len(key)] if idx + len(key) < len(norm) else ""
            if re.fullmatch(r"[a-z0-9]", before or " ") or re.fullmatch(r"[a-z0-9]", after or " "):
                continue
        url = _INDEX[key]
        if not url or url in seen:
            continue
        seen.add(url)
        title = _TITLE.get(key) or _TITLE.get(_key(ALIASES.get(key, ""))) or key
        # 固定表里全小写的条目名（java / flask / git…）展示时首字母大写，不影响 URL 白名单
        if title and title[0].islower() and title.isalpha():
            title = title[0].upper() + title[1:]
        out.append({"title": title, "url": url, "why": "回答涉及的技术点"})
        if len(out) >= limit:
            break
    return out
