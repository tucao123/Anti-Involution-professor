# 职引者 ZHIYIN · FastAPI BFF 镜像
# 构建：docker compose build api
# 说明：默认安装「轻量服务依赖」（celery/redis/psycopg/neo4j/langgraph/qdrant-client）
#       以及本地 BGE 语义检索所需的 torch(CPU) + sentence-transformers + 权重。
#       BGE 让洞察页「检索证据」能从 qdrant-cloud 召回岗位样本；缺依赖时自动降级 hash 投影。
#       INSTALL_BGE=0 可构建不含 BGE 的轻量镜像（用于低配环境的离线冒烟）。
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-optional.txt ./
RUN pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

ARG INSTALL_SERVICE_DEPS=1
# 可选服务依赖与本机共用同一份清单，避免 Dockerfile 手工列包漂移
RUN if [ "$INSTALL_SERVICE_DEPS" = "1" ]; then \
      pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements-optional.txt ; \
    fi

ARG INSTALL_BGE=1
# 本地 BGE 语义检索：CPU 版 torch + sentence-transformers/transformers（清华源）。
# 固定版本用于对齐本地 512 维模型快照，等价 requirements-bge.txt 的镜像专用口径。
# 阿里云 pytorch 镜像的 +cpu 本地版本号无法用 pip `==` 精确匹配（索引不列出版本），
# 改为直接下载 wheel 再本地安装；CPU 版约 170MB，避免 CUDA 版多出 5G+ 显卡依赖。
RUN if [ "$INSTALL_BGE" = "1" ]; then \
      python -c "import urllib.request; urllib.request.urlretrieve('https://mirrors.aliyun.com/pytorch-wheels/cpu/torch-2.6.0%2Bcpu-cp313-cp313-linux_x86_64.whl', '/tmp/torch-2.6.0+cpu-cp313-cp313-linux_x86_64.whl')" && \
      pip install --no-cache-dir /tmp/torch-2.6.0+cpu-cp313-cp313-linux_x86_64.whl && rm -f /tmp/torch-2.6.0+cpu-cp313-cp313-linux_x86_64.whl && \
      pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple "sentence-transformers==3.4.1" "transformers==4.49.0" ; \
    fi

COPY *.py ./
# 前端页面全部由 server.py 从 ROOT 读取：主入口 workbench、登录页、旧单页与演示配置缺一即 404/500
COPY workbench.html login.html ./
# 自带干净模板：运行时首次启动用它初始化 .templates/resume/default，公网无需管理员手工上传
COPY data/default_template ./data/default_template
# 内置国内岗位样本统计（技能词频/SAFI 象限）：洞察页「岗位能力」依赖它，缺则 /api/market 500
COPY data/domestic_market_stats.json ./data/domestic_market_stats.json
# BGE 权重快照（约 92MB，官方 modules.json + model.safetensors + tokenizer）：
# 放到 HF 缓存标准路径，embedding._bge_model_path() 会据此返回本地绝对路径，
# 避免 .no_exist 缓存标记导致 SentenceTransformer 用 mean pooling 重建而丢 CLS/Normalize。
COPY data/bge_model_snapshot /root/.cache/huggingface/hub/models--BAAI--bge-small-zh-v1.5/snapshots/bge-local
COPY core ./core
COPY stores ./stores
COPY routers ./routers
COPY agents ./agents
COPY deploy ./deploy

EXPOSE 8848

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8848/api/health', timeout=3)" || exit 1

CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8848"]
