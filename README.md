# 职引者 ZHIYIN

给「急着面试却不知道投哪儿」的应届生，一份能照着做决定的证据清单。

主入口是**功能页面**（`http://127.0.0.1:8848/workbench.html`）：左侧四步主流程
（简历润色 → 洞察对齐 → 定向学习 → 模拟面试），右下角常驻 **AI 辅导**侧栏随时对话。
系统只给证据、方向和可执行动作，不预测薪资、不下岗位判决、不编造经历。

- 后端：FastAPI BFF（`server.py` + `routers/`），单进程即可运行。
- 前端：`workbench.html`（功能页面）+ `login.html`（登录），无构建步骤。
- 解析：本机 Qwen3-VL 视觉模型。本机运行时简历图片 / PDF / DOCX 不出机；公网部署经 SSH 反向隧道把请求送回本机推理，图片会先上传到服务器再回本机，详见[部署方案 §13](docs/部署/服务器部署方案-20261201.md)。
- 智能：专家 Agent（LangGraph）+ RAG 混合检索，用户自带 LLM 或服务端可选 LLM。
- 数据：账号存本地加密文件或 PostgreSQL；向量库 Qdrant Cloud，缺服务时本地降级。
- 定位：仅用于研究与学习，不得用于任何商业行为（见 `usage_policy.py`）。

---

## 1. 启动

### 1.1 本地一键启动（Windows）

双击 `start.bat`。脚本会检查依赖、在 11434 端口未监听时拉起项目内置 Ollama
（模型目录 `.ollama-models/`），再启动 BFF。无需系统安装 Ollama、无需管理员权限。
内置程序在 `.ollama-runtime/`，模型 `qwen3-vl:4b-instruct` 约 3.2G，均已 gitignore。

### 1.2 手动启动（两个终端）

```bash
# 终端 1：本机视觉模型（简历解析、本机润色必需）
OLLAMA_MODELS=<项目根目录>/.ollama-models OLLAMA_HOST=127.0.0.1:11434 .ollama-runtime/ollama.exe serve

# 终端 2：BFF
python -m pip install -r requirements.txt
python server.py
```

访问 `http://127.0.0.1:8848/`（根路径与 `/workbench.html` 都指向功能页面），未登录会跳登录页。

常用参数：`python server.py --port 8849` 改端口；容器内用 `--host 0.0.0.0 --port 8848`。
重启电脑后本机模型不会自启，需重新启动终端 1 或双击 `start.bat`，否则简历解析报 `UNREACHABLE`。

确认服务状态：

```bash
curl http://127.0.0.1:8848/api/health
curl http://127.0.0.1:11434/api/tags          # 应列出 qwen3-vl:4b-instruct
curl http://127.0.0.1:8848/api/local-vlm/status
```

### 1.3 服务器部署

服务器项目目录 `/opt/zhiyin`，systemd / Docker Compose 托管，nginx 反代 80 端口。
完整步骤、环境变量映射与踩坑记录见 [`服务器部署方案-20261201.md`](docs/部署/服务器部署方案-20261201.md)。

```bash
cd /opt/zhiyin
git pull origin master
sudo docker compose --profile vlm-tunnel up -d --build api vlm-relay
```

改动代码后必须重建镜像（`git pull` 不会更新运行中的容器）。`vlm-relay` 与 api 共享网络命名空间，需一起重建。

### 1.4 配置

配置优先级：进程环境变量 > `--env-file` / `ZHIYIN_ENV_FILE` > 项目根 `.env` > `.zhiyin_key_path` 指向的外部文件。
复制 `.env.example` 为 `.env` 即可开始；`.env` 已 gitignore，绝不入库。完整键名与注释见 `.env.example`。

| 配置 | 用途 | 默认 / 说明 |
|---|---|---|
| `AUTH_SECRET` | 会话令牌签名、账号加密 | 强烈建议配置；不配则每次启动随机，重启后需重新登录 |
| `AUTH_ACCOUNTS_BACKEND` | 账号存储后端 | `file`（本地加密 JSON）/ `postgres`（正式部署） |
| `ADMIN_PASSWORD_HASH` | 管理员登录 | `python -c "import auth;print(auth.make_admin_hash('强密码'))"` 生成；不配则管理员登录返回 503 |
| `AUTH_MODE` / `AUTH_REQUIRE_LOGIN` | 鉴权强度 | `optional` / `true`（页面级强制登录） |
| `SMTP_*` / `APP_BASE_URL` | 邮箱找回密码 | 配好发信邮箱与授权码后，用户可自助重置密码 |
| `QWEN_API_KEY` / `LLM_ENABLED` | 服务端兜底 LLM | 默认 `false`；用户也可在个人中心自带 LLM |
| `QDRANT_*` / `QDRANT_ALLOW_WRITE` | 云向量库 | 只收 D 级脱敏岗位知识；写入需 `Q18.json` 回执双闸门 |
| `LOCAL_VLM_*` | 本机视觉模型 | 端点固定 `127.0.0.1:11434`、模型 `qwen3-vl:4b-instruct` |

`GET /api/config` 只返回「是否配置 / 来源类别」，不返回任何密钥值。

---

## 2. 功能实现

### 2.1 功能页面（四步主流程）

| 步骤 | 前端 | 后端 | 关键约束 |
|---|---|---|---|
| 简历润色 | 粘贴文本或拖入图片 / PDF / DOCX 解析 | `/api/local-vlm/extract`、`/api/resume-polish`、`/api/resume-export` | 本机模式原文不出机；公网模式图片经跳板先上传服务器再回本机推理；只润色不编造；事实闸门拦截输入没有的数字 / 年份 / 专名 |
| 洞察对齐 | 要求—证据三态对照 | `/api/market`、`/api/jtbd/*`、`/api/insight/context` | 有证据 / 待核实 / 明确缺口 / 未知四态；无百分比总分；每条可反驳 |
| 定向学习 | 岗位学习路径图 | `/api/expert/context`、`learning_links.py` | 只给 2–8 个技术栈方向与学习顺序，官方文档链接查固定字典；不排周次、不点名课程 |
| 模拟面试 | 四阶段出题 / 反馈 / 报告 | `/api/hybrid/search` + 面试 Agent | 只传向量库 D 级脱敏片段；LLM 不可用时回退固定题 |

投递看板存浏览器 `localStorage`，不上传服务端。

### 2.2 简历润色

- 全站只有一个解析入口（润色页 `parse-drop`），解析一次字段回填润色与洞察；手写改过的字段不被覆盖。
- 姓名 / 电话 / 邮箱先在浏览器替换为占位符再提交；解析与润色只调本机 Ollama，请求与输出双向过 `privacy.scan_pii`。
- 表达范式卡片由管理员维护（无实体、无数字的句式骨架），润色时作句式示范注入本机模型；召回与采纳分开记录。
- 深度编排 `layout_plan_v1` 在事实闸门后确定性生成，经四层校验后拆段，任一环节不通过自动回退确定性拆段。
- 导出在服务端内存填充唯一 DOCX 模板后下载，不写用户文件、响应 `no-store`；打印版 PDF 在浏览器生成。
- 模型双模式：本机 / 线上滑动开关，线上失败自动降级本机；线上出网前去标识化，回包后原地回填真名。

### 2.3 AI 辅导（RAG 上下文驱动）

右下角常驻侧栏，不是主流程步骤。定位：解答面试与定向学习疑问、查询岗位要求、结合简历与各功能上下文召回答案。

- 本地规则先把问题判成 `docs / job / interview / project / general` 五类意图。
- 按意图多路检索：`docs` 走学习文档 + 固定官方链接表，`interview` 走岗位 + 话术双索引，`job / project` 走岗位路。
- 证据闸门判断是否需要补检索一轮，回答经事实校验（URL 白名单、证据标题锚定）。
- 个人上下文来自 `COACH_CTX` 内存快照；用户简历与对话原文不写库、不落盘。
- 模型不生成 URL、不编造项目事实与指标；材料不足时明确标注。

实现见 `coach.py`、`agents/coach_graph.py`、`agents/dispatch.py`。

### 2.4 登录与账号

- 账号密码注册 / 登录 / 改密：用户名或邮箱 + 密码，密码用 PBKDF2-HMAC-SHA256 加盐哈希；连续失败 5 次锁定 60 秒。
- 邮箱找回密码：`/api/auth/password/forgot` 发一次性重置链接（令牌只存哈希、30 分钟有效、用后即删、防账号枚举）。
- 管理员独立密码登录，未配置哈希时返回 503（演示凭据已彻底移除）。
- 微信 / GitHub OAuth：配齐真实凭据走标准授权；未配置返回 503，不降级演示身份。
- 会话为 HMAC 签名令牌存 httpOnly cookie；state 防 CSRF、一次性；登出即撤销。
- 小程序适配层：`/api/auth/wx/login`、`/api/mini/*`（简历解析 / 导出 / 任务轮询），token 与 cookie 双通道鉴权。
- 注册恒为 personal，无自我提权路径；写端点角色映射集中在 `server.py` 的 `_ROLE_FOR_WRITE`。

### 2.5 专家 Agent 编排

六个专家任务（洞察 / 辅导 / 定向学习路径 / 面试出题 / 答题反馈 / 报告）由 LangGraph 状态图编排：

- `insight_graph`：字段提取 → 检索 → 解读 → 补学动作 → 校验
- `coach_graph`：意图分流 → 多路检索 → 证据判断 → 回答 → 事实闸门
- `learning_graph`：证据检索 → 技术栈方向生成 → Pydantic 校验 + 固定链接查表（仅 3 节点）
- `interview_graph`：缺口入状态 → 双索引检索 → 出题 / 反馈 / 报告 → 校验，断点续跑（`/api/llm` 透传 `thread_id`，同一场面试复用同一检查点；`POST /api/interview/resume` 只回阶段与计数，回答原文不进 checkpointer）

结构化输出统一用 LangChain `with_structured_output`；缺依赖、端点不支持或网络失败时自动回落固定链路，任何降级都不放宽 PII / 原文 / 审计 / 校验。运行态查 `/api/agents/status`。

### 2.6 知识与 RAG

- 知识只由管理员主动提供：管理后台粘贴文本 / 上传截图（浏览器本地 OCR）/ 导入 CSV / 面试话术。系统不访问任何第三方页面。
- 入库链路：PII 脱敏 → 仅岗位信息 → 切片 → 本地 BGE 向量化 → Qdrant 云 RAG，经 `outbound_guard` + Q18 双闸门，可按 chunk id 删除。
- 混合检索 `hybrid.py`：稀疏 + 稠密双路 → RRF(k=60) → 分级过滤 → 去重。
- 向量化固定本地 BGE（`BAAI/bge-small-zh-v1.5`，512 维）；Qdrant Cloud 只收 D 级脱敏样本，不可达时降级本地内存索引。
- 用户自带 JD 走独立链路：技能抽取、PII 脱敏、原文零落盘，不产出市场级结论。

### 2.7 组件与降级

| 组件 | 真服务 | 降级 | 状态端点 |
|---|---|---|---|
| 语言模型 | 用户自带 / qwen | 离线规则引擎 | `/api/llm/status` |
| Embedding | 本地 BGE | 确定性 hash 投影 | `/api/embedding/status` |
| 向量库 | Qdrant Cloud REST | 本地内存索引 | `/api/vector/status` |
| 编排 | LangGraph StateGraph | 标准库状态图 | `/api/graph/status` |
| 关系库 / 缓存 / 图库 | PostgreSQL / Redis / Neo4j | SQLite / 进程内 TTL / 邻接表 | `/api/stores/status` |
| 异步任务 | Celery + Redis | eager 同步 | `/api/tasks/status` |
| 可观测 | Prometheus | 纯标准库 `/metrics` | `/metrics`、`/api/slo` |

可选服务依赖在 `requirements-optional.txt`（Dockerfile 直接引用），本机 BGE 语义向量依赖在 `requirements-bge.txt`，缺失均不影响启动并如实标注降级后端。

### 2.8 隐私与合规

- C 级用户数据（JD / 简历 / OCR）默认不外发到第三方 LLM / 向量库：`ALLOW_CLOUD_FOR_USER_DATA=false`。公网部署走跳板时，图片解析请求会先上传服务器再经隧道回本机推理，见[部署方案 §13](docs/部署/服务器部署方案-20261201.md)。
- 原文不落盘、不进向量库；审计只记哈希链；支持一键删除。
- 跨会话画像按身份 hash 隔离、只存摘要、可清除；学习方向勾选只存本机 `localStorage`。
- 回执闸门 `approval_gate.py`：编号 / 出具方 / 有效期 / 范围双闸门，只读、无自我授权入口。
- 全项目使用限制条款见 `usage_policy.py` 与 `GET /api/project/usage`。
- 工程侧过程控制不构成法律意见，最终边界以法务书面结论为准。

---

## 3. 测试

```bash
python tests/run_all.py              # 全部：static + unit + perf + HTTP + E2E + offline + visual
python tests/run_all.py --only unit  # 单组：static | unit | perf | http | e2e | offline | visual
python tests/run_all.py --skip-e2e   # 无浏览器环境时跳过 E2E
python tests/run_all.py --only perf  # 真实模型耗时 SLO
```

HTTP / perf / E2E 需要服务已在运行，默认 `http://127.0.0.1:8848`，可用 `ZHIYIN_BASE_URL` 覆盖。
浏览器用例自动探测 Chrome / Edge，找不到会跳过。当前基线：unit 组全绿，static 通过。

`tests/eval_minimal.py` 是离线最小标注集评测：`data/eval_minimal.json` 含 20 条 D 级脱敏样本与
20 条人工标注查询，按同一 chunk 口径跑稀疏单路、稠密单路与 RRF 融合，输出 hit@5 / precision@5 /
MRR@5 与双通道一致数；只评价召回与排序，不含 LLM 裁判、不评价生成答案质量，不污染真实索引与审计链。

---

## 4. 目录

```
server.py               FastAPI BFF 组装、中间件、鉴权闸门、异常兜底、静态页
core/                   六层真实现（retrieval / models / resume / security / insight / runtime）；根目录同名 .py 为兼容转发
routers/                按域拆分的 API 路由（auth / jtbd / privacy / resume / vector / knowledge / expert / ops / mini 等）
  common.py             共享请求模型与 helper
auth.py / local_accounts.py / password_reset.py   认证、账号、邮箱找回
secure_config.py        安全配置（凭据仅在内存，不回显）
coach.py                本地多轮辅导与意图分流
agents/                 LangGraph 四张图与工具层
local_vlm.py            本机 Qwen3-VL 解析与润色
llm.py / user_llm.py    用户自带 LLM + 云端专家 prompt / 结构化输出 / 外发闸门
resume_llm.py / resume_templates.py / docx_template.py / phrase_cards.py / layout_plan.py   简历润色与导出
embedding.py / vector_store.py / hybrid.py / knowledge_ingest.py   向量化、检索、知识入库
jtbd.py / market.py / user_jd.py / job_info.py     功能页面、市场口径、用户 JD
outbound_guard.py / approval_gate.py / privacy.py / usage_policy.py   合规闸门与隐私
stores/                 PostgreSQL / Redis / Neo4j 适配器与 DDL
workbench.html / login.html                      前端页面
web/                    Next.js 控制台（可选）
deploy/                 SQL / Cypher 初始化与监控配置
Dockerfile / docker-compose.yml / start.bat / start_vlm_tunnel.sh   部署与启动
tests/                  自包含回归套件（run_all.py 为入口）
docs/技术/技术文档.md / SLO.md / docs/部署/服务器部署方案-20261201.md   架构、SLO、部署文档
docs/合规/合规与授权沟通稿.md / docs/合规/待书面结论事项与回执清单.md / docs/合规/数据出境与公开元数据条款清单.md / docs/合规/采集信息分类说明.md   合规沟通与回执留档
```

---

## 5. 已知边界

- 前端只在 `localStorage` 保存非敏感 UI 状态，不保存 JD 原文、简历、OCR 文本、面试回答或报告。
- 本机能解析图片 / PDF / DOCX，但解析依赖本机 Ollama 在跑；未启动时可直接手写字段。
- 向量库 / 关系库 / 缓存等外部组件「真服务可用则用、不可用则本地降级」，状态在 `/api/*/status` 如实标注。
- 自动爬取与截图执行体已移除，`/api/capture/*` 只保留只读策略声明（不改变任何成像采集能力）。
- 五项待书面结论（B1 / Q18 / Q19 / Q21 / B3）见 `docs/合规/待书面结论事项与回执清单.md`；`legal_review=pending` 表示工程状态，不是法务结论。
- 小程序登录需配置 `MINIPROGRAM_APPID/SECRET` 与 HTTPS 合法域名；未配置时为演示模式。
- 浏览器 E2E 与真实模型 SLO 依赖本机环境（Chrome、Ollama、qwen），不可用时优雅跳过。

本文档中的合规判断均为工程侧过程控制，不构成法律意见，最终边界以法务书面结论为准。
