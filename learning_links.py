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
    # ---------- AI / LLM 工程栈（官方文档首页，不指向具体教程页） ----------
    "langchain": "https://docs.langchain.com/",
    "langgraph": "https://docs.langchain.com/oss/python/langgraph/overview",
    "langsmith": "https://docs.langchain.com/langsmith/home",
    "langflow": "https://docs.langflow.org/",
    "llamaindex": "https://docs.llamaindex.ai/",
    "haystack": "https://docs.haystack.deepset.ai/",
    "dify": "https://docs.dify.ai/",
    "fastgpt": "https://doc.fastgpt.cn/",
    "ragflow": "https://ragflow.io/docs/dev/",
    "n8n": "https://docs.n8n.io/",
    "coze": "https://www.coze.cn/open/docs",
    "openai": "https://platform.openai.com/docs",
    "anthropic": "https://docs.anthropic.com/",
    "gemini": "https://ai.google.dev/gemini-api/docs",
    "huggingface": "https://huggingface.co/docs",
    "transformers": "https://huggingface.co/docs/transformers/",
    "datasets": "https://huggingface.co/docs/datasets/",
    "diffusers": "https://huggingface.co/docs/diffusers/",
    "peft": "https://huggingface.co/docs/peft/",
    "accelerate": "https://huggingface.co/docs/accelerate/",
    "sentence-transformers": "https://www.sbert.net/",
    "tgi": "https://huggingface.co/docs/text-generation-inference/",
    "ollama": "https://docs.ollama.com/",
    "vllm": "https://docs.vllm.ai/",
    "sglang": "https://docs.sglang.ai/",
    "lmdeploy": "https://lmdeploy.readthedocs.io/",
    "xinference": "https://xinference.ai/documentation/",
    "modelscope": "https://modelscope.cn/docs",
    "milvus": "https://milvus.io/docs",
    "pinecone": "https://docs.pinecone.io/",
    "chroma": "https://docs.trychroma.com/",
    "qdrant": "https://qdrant.tech/documentation/",
    "weaviate": "https://docs.weaviate.io/",
    "faiss": "https://github.com/facebookresearch/faiss/wiki",
    "lancedb": "https://lancedb.github.io/lancedb/",
    "pgvector": "https://github.com/pgvector/pgvector",
    "semantic-kernel": "https://learn.microsoft.com/en-us/semantic-kernel/",
    "autogen": "https://microsoft.github.io/autogen/stable/",
    "crewai": "https://docs.crewai.com/",
    "dspy": "https://dspy.ai/",
    "litellm": "https://docs.litellm.ai/docs/",
    "promptflow": "https://microsoft.github.io/promptflow/",
    "gradio": "https://www.gradio.app/docs/",
    "streamlit": "https://docs.streamlit.io/",
    "ragas": "https://docs.ragas.io/",
    "langfuse": "https://langfuse.com/docs",
    "arize-phoenix": "https://docs.arize.com/phoenix/",
    "guardrails": "https://docs.guardrailsai.com/",
    "whylabs": "https://docs.whylabs.ai/",
    "deepspeed": "https://www.deepspeed.ai/",
    "megatron": "https://docs.nvidia.com/megatron-core/",
    "triton": "https://triton-lang.org/main/index.html",
    "tensorrt": "https://docs.nvidia.com/deeplearning/tensorrt/",
    "cuda": "https://docs.nvidia.com/cuda/",
    "onnx": "https://onnx.ai/onnx/intro/",
    "onnxruntime": "https://onnxruntime.ai/docs/",
    "jax": "https://docs.jax.dev/",
    "paddlepaddle": "https://www.paddlepaddle.org.cn/documentation/docs/zh/index.html",
    "mindspore": "https://www.mindspore.cn/docs/",
    "lightgbm": "https://lightgbm.readthedocs.io/",
    "xgboost": "https://xgboost.readthedocs.io/",
    "catboost": "https://catboost.ai/docs/",
    "mlflow": "https://mlflow.org/docs/latest/index.html",
    "wandb": "https://docs.wandb.ai/",
    "swanlab": "https://docs.swanlab.cn/",
    "dvc": "https://dvc.org/doc",
    "feast": "https://docs.feast.dev/",
    "polars": "https://docs.pola.rs/",
    "duckdb": "https://duckdb.org/docs/",
    "dask": "https://docs.dask.org/",
    "ray": "https://docs.ray.io/",
    "modal": "https://modal.com/docs/guide",
    "prefect": "https://docs.prefect.io/",
    "dagster": "https://docs.dagster.io/",
    "kedro": "https://docs.kedro.org/",
    "metaflow": "https://docs.metaflow.org/",
    "evidently": "https://docs.evidentlyai.com/",
    "great-expectations": "https://docs.greatexpectations.io/",
    "neptune": "https://docs.neptune.ai/",
    "clearml": "https://clear.ml/docs/latest/docs/",
    # ---------- 后端与 Python 生态 ----------
    "starlette": "https://www.starlette.io/",
    "uvicorn": "https://www.uvicorn.org/",
    "gunicorn": "https://docs.gunicorn.org/",
    "tornado": "https://www.tornadoweb.org/",
    "sanic": "https://sanic.dev/",
    "litestar": "https://docs.litestar.dev/",
    "nicegui": "https://nicegui.io/documentation",
    "thrift": "https://thrift.apache.org/docs/",
    "socket.io": "https://socket.io/docs/v4/",
    "rq": "https://python-rq.org/docs/",
    "apscheduler": "https://apscheduler.readthedocs.io/",
    "pydantic": "https://docs.pydantic.dev/",
    "typer": "https://typer.tiangolo.com/",
    "click": "https://click.palletsprojects.com/",
    "rich": "https://rich.readthedocs.io/",
    "loguru": "https://loguru.readthedocs.io/",
    "httpx": "https://www.python-httpx.org/",
    "requests": "https://requests.readthedocs.io/",
    "aiohttp": "https://docs.aiohttp.org/",
    "alembic": "https://alembic.sqlalchemy.org/",
    "keycloak": "https://www.keycloak.org/documentation",
    "jwt": "https://jwt.io/introduction",
    "oauth": "https://oauth.net/2/",
    # ---------- 前端 ----------
    "solid": "https://www.solidjs.com/docs/latest",
    "qwik": "https://qwik.dev/docs/",
    "astro": "https://docs.astro.build/",
    "nuxt": "https://nuxt.com/docs",
    "remix": "https://remix.run/docs",
    "sveltekit": "https://svelte.dev/docs/kit/introduction",
    "rollup": "https://rollupjs.org/",
    "esbuild": "https://esbuild.github.io/",
    "swc": "https://swc.rs/docs/getting-started",
    "babel": "https://babeljs.io/docs/",
    "parcel": "https://parceljs.org/docs/",
    "npm": "https://docs.npmjs.com/",
    "yarn": "https://yarnpkg.com/",
    "pnpm": "https://pnpm.io/",
    "bun": "https://bun.sh/docs",
    "deno": "https://deno.com/",
    "eslint": "https://eslint.org/docs/latest/",
    "prettier": "https://prettier.io/docs/",
    "jest": "https://jestjs.io/docs/getting-started",
    "vitest": "https://vitest.dev/guide/",
    "mocha": "https://mochajs.org/",
    "cypress": "https://docs.cypress.io/",
    "testing-library": "https://testing-library.com/docs/",
    "storybook": "https://storybook.js.org/docs",
    "three.js": "https://threejs.org/docs/",
    "d3.js": "https://d3js.org/",
    "echarts": "https://echarts.apache.org/handbook/zh/get-started/",
    "chart.js": "https://www.chartjs.org/docs/",
    "leaflet": "https://leafletjs.com/reference.html",
    "mapbox": "https://docs.mapbox.com/",
    "bootstrap": "https://getbootstrap.com/docs/",
    "material ui": "https://mui.com/material-ui/getting-started/",
    "antd": "https://ant.design/docs/react/introduce-cn",
    "element plus": "https://element-plus.org/zh-CN/guide/installation.html",
    "shadcn/ui": "https://ui.shadcn.com/docs",
    "zustand": "https://zustand.docs.pmnd.rs/",
    "redux": "https://redux.js.org/",
    "mobx": "https://mobx.js.org/",
    "pinia": "https://pinia.vuejs.org/",
    "vuex": "https://vuex.vuejs.org/",
    "tanstack query": "https://tanstack.com/query/latest/docs",
    "react router": "https://reactrouter.com/",
    "vue router": "https://router.vuejs.org/",
    "axios": "https://axios-http.com/docs/intro",
    "apollo": "https://www.apollographql.com/docs/",
    "trpc": "https://trpc.io/docs",
    "zod": "https://zod.dev/",
    "react hook form": "https://react-hook-form.com/docs",
    "ionic": "https://ionicframework.com/docs",
    "electron": "https://www.electronjs.org/docs/latest",
    "tauri": "https://v2.tauri.app/start/",
    "expo": "https://docs.expo.dev/",
    # ---------- 移动端 / 小程序 ----------
    "dart": "https://dart.dev/docs",
    "unity": "https://docs.unity3d.com/Manual/index.html",
    "cocos": "https://docs.cocos.com/creator/manual/zh/",
    "wechat mini program": "https://developers.weixin.qq.com/miniprogram/dev/framework/",
    "wechat official account": "https://developers.weixin.qq.com/doc/",
    "alipay mini program": "https://opendocs.alipay.com/mini/introduce",
    "harmonyos": "https://developer.huawei.com/consumer/cn/doc/",
    # ---------- 数据库 ----------
    "mariadb": "https://mariadb.com/kb/en/documentation/",
    "oracle": "https://docs.oracle.com/en/database/oracle/oracle-database/",
    "sql server": "https://learn.microsoft.com/zh-cn/sql/sql-server/",
    "cockroachdb": "https://www.cockroachlabs.com/docs/stable/",
    "tidb": "https://docs.pingcap.com/zh/tidb/stable",
    "oceanbase": "https://www.oceanbase.com/docs",
    "dameng": "https://eco.dameng.com/document/dm/zh-cn/",
    "cassandra": "https://cassandra.apache.org/doc/latest/",
    "hbase": "https://hbase.apache.org/book.html",
    "influxdb": "https://docs.influxdata.com/influxdb/",
    "timescaledb": "https://docs.timescale.com/",
    "neo4j": "https://neo4j.com/docs/",
    "couchdb": "https://docs.couchdb.org/",
    "dynamodb": "https://docs.aws.amazon.com/zh_cn/amazondynamodb/latest/developerguide/",
    "firestore": "https://firebase.google.com/docs/firestore",
    "supabase": "https://supabase.com/docs",
    "firebase": "https://firebase.google.com/docs",
    "prisma": "https://www.prisma.io/docs/",
    "typeorm": "https://typeorm.io/",
    "sequelize": "https://sequelize.org/docs/v6/",
    "mongoose": "https://mongoosejs.com/docs/",
    "pymongo": "https://pymongo.readthedocs.io/",
    "psycopg": "https://www.psycopg.org/psycopg3/docs/",
    "druid": "https://druid.apache.org/docs/latest/",
    "doris": "https://doris.apache.org/docs/",
    "starrocks": "https://docs.starrocks.io/",
    "trino": "https://trino.io/docs/current/",
    # ---------- 大数据 ----------
    "zookeeper": "https://zookeeper.apache.org/doc/current/",
    "iceberg": "https://iceberg.apache.org/docs/latest/",
    "delta lake": "https://docs.delta.io/latest/index.html",
    "hudi": "https://hudi.apache.org/docs/overview",
    "beam": "https://beam.apache.org/documentation/",
    # ---------- 云原生 / 运维 ----------
    "helm": "https://helm.sh/docs/",
    "istio": "https://istio.io/latest/docs/",
    "envoy": "https://www.envoyproxy.io/docs/envoy/latest/",
    "jaeger": "https://www.jaegertracing.io/docs/",
    "zipkin": "https://zipkin.io/pages/documentation.html",
    "loki": "https://grafana.com/docs/loki/latest/",
    "fluentd": "https://docs.fluentd.org/",
    "logstash": "https://www.elastic.co/docs/reference/logstash",
    "kibana": "https://www.elastic.co/docs/reference/kibana",
    "vault": "https://developer.hashicorp.com/vault/docs",
    "consul": "https://developer.hashicorp.com/consul/docs",
    "gitlab ci": "https://docs.gitlab.com/ee/ci/",
    "circleci": "https://circleci.com/docs/",
    "argocd": "https://argo-cd.readthedocs.io/",
    "traefik": "https://doc.traefik.io/traefik/",
    "haproxy": "https://docs.haproxy.org/",
    "systemd": "https://www.freedesktop.org/software/systemd/man/",
    "zsh": "https://zsh.sourceforge.io/Doc/",
    "ssh": "https://www.openssh.com/manual.html",
    "curl": "https://curl.se/docs/",
    "jq": "https://jqlang.github.io/jq/manual/",
    "cmake": "https://cmake.org/cmake/help/latest/",
    "make": "https://www.gnu.org/software/make/manual/",
    "gcc": "https://gcc.gnu.org/onlinedocs/",
    "clang": "https://clang.llvm.org/docs/",
    "gdb": "https://sourceware.org/gdb/current/onlinedocs/gdb/",
    "openstack": "https://docs.openstack.org/",
    # ---------- 云厂商 ----------
    "gcp": "https://cloud.google.com/docs",
    "aliyun": "https://help.aliyun.com/",
    "tencent cloud": "https://cloud.tencent.com/document/product",
    "huawei cloud": "https://support.huaweicloud.com/",
    "serverless": "https://www.serverless.com/framework/docs",
    "lambda": "https://docs.aws.amazon.com/zh_cn/lambda/latest/dg/",
    "ecs": "https://docs.aws.amazon.com/zh_cn/AmazonECS/latest/developerguide/",
    "cloudformation": "https://docs.aws.amazon.com/zh_cn/AWSCloudFormation/latest/UserGuide/",
    # ---------- 测试 / 质量 / 安全 ----------
    "unittest": "https://docs.python.org/zh-cn/3/library/unittest.html",
    "jmeter": "https://jmeter.apache.org/usermanual/index.html",
    "locust": "https://docs.locust.io/",
    "k6": "https://grafana.com/docs/k6/latest/",
    "sonarqube": "https://docs.sonarsource.com/sonarqube/",
    "allure": "https://allurereport.org/docs/",
    "coverage": "https://coverage.readthedocs.io/",
    "owasp": "https://owasp.org/www-project-top-ten/",
    "nmap": "https://nmap.org/book/man.html",
    "wireshark": "https://www.wireshark.org/docs/",
    "openssl": "https://docs.openssl.org/",
    "letsencrypt": "https://letsencrypt.org/docs/",
    # ---------- 办公 / 设计 / 通用 ----------
    "blender": "https://docs.blender.org/manual/zh-hans/latest/",
    "latex": "https://www.latex-project.org/help/documentation/",
    "word": "https://support.microsoft.com/zh-cn/word",
    "powerpoint": "https://support.microsoft.com/zh-cn/powerpoint",
    "markdown": "https://commonmark.org/help/",
    "http": "https://developer.mozilla.org/zh-CN/docs/Web/HTTP",
    "websocket": "https://developer.mozilla.org/zh-CN/docs/Web/API/WebSockets_API",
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
    # AI / LLM 常用缩写（紧凑写法，_key 归一化后可直接命中）
    "hf": "huggingface", "hfhub": "huggingface",
    "lc": "langchain", "langchainjs": "langchain", "langchain4j": "langchain",
    "lg": "langgraph", "sbert": "sentence-transformers",
    "hftransformers": "transformers", "hfdatasets": "datasets", "hfdiffusers": "diffusers",
    "paddle": "paddlepaddle", "tritoninferenceserver": "tensorrt",
    "nuxt3": "nuxt", "vue2": "vue", "react18": "react",
    "googlecloud": "gcp",
    "sonar": "sonarqube", "damengdb": "dameng",
    "wechat": "wechat mini program", "小程序": "wechat mini program",
    "公众号": "wechat official account", "支付宝小程序": "alipay mini program",
    "鸿蒙": "harmonyos", "arkts": "harmonyos", "达梦": "dameng",
    "sqlserver": "sql server", "mssqlserver": "sql server",
    "tencentcloud": "tencent cloud", "aliyuncs": "aliyun", "huaweicloud": "huawei cloud",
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
