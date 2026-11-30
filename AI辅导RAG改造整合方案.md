# AI 辅导 RAG 改造整合方案

> 状态：方案待确认，本轮未改业务代码  
> 日期：2026-11-30  
> 适用对象：常驻「AI 辅导」侧栏

## 0. 一句话目标

把 AI 辅导从“通用岗位补学教练”改成**个人上下文驱动的分流 RAG 答疑**：

- 能解答**面试环节**的题、追问、报告建议；
- 能解答**定向学习环节**的技术栈、文档、学习顺序；
- 能查询**岗位要求**；
- 回答依据来自「用户简历 / 各功能回答」生成的检索条件与向量库公共知识证据。

## 1. 红线与边界

1. 用户简历和各功能回答**不写入共享向量库**，只作为检索条件与回答证据，避免破坏“用户原文零落盘、不进向量库”的承诺。
2. 向量库继续只放 D 级公共知识：`job_info`、`interview_talk`、新增 `learning_doc`。
3. 官方文档链接只来自 `learning_links.py` 固定表，模型不得生成 URL。
4. 外发前继续走 `llm.assert_outbound_safe()`；payload 字段名用 `profile_summary / app_context`，避开 `resume_text / raw_text / user_text / jd_text` 等 C 级拦截字段。
5. 本地 / 线上双模式保留，禁止静默降级不提示。
6. 若将来确需“用户产物可检索”，只能做**会话内临时索引**：默认关闭、TTL 30 分钟、清除会话即删，绝不写 Qdrant / 共享库。

## 2. 当前问题与改造切口

| 症状 | 根因 | 改造切口 |
|---|---|---|
| 问“学习文档”却回“本周动作” | `COACH_SYSTEM_PROMPT` / `TASKS['coach']` 锁死“补什么、怎么练、怎么表达” | 意图分流 + 按意图写 prompt |
| 问“我这个项目”却泛泛而谈 | `/api/llm` payload 没有 `project`，项目在 `#ivProj` / 解析结果里 | 新增 `project` 字段与 `COACH_CTX` |
| 给不出官方文档 | `learning_links.py` 只接在定向学习页 | 新增 `docs` 输出字段与 `learning_doc` 检索路 |
| 意图判断不准 | 前端传 `intent: msg.slice(0,120)`，原话被塞进意图字段 | 本地规则输出结构化意图 |
| “本周动作”总是出现 | `workbench.html:1869` 固定渲染 `focus` | `focus` 按意图条件输出 |

## 3. 目标链路

```text
用户问题 + COACH_CTX
        ↓
本地意图分流（docs / job / interview / project / general）
        ↓
多路检索（job_info / interview_talk / learning_doc + 固定链接）
        ↓
证据闸门（URL 白名单、证据标题校验、事实锚定）
        ↓
结构化回答（answer / docs / evidence / trace / optional focus）
        ↓
会话摘要回流（只存结构化摘要，不存原文）
```

## 4. 前端：新增 `COACH_CTX` 内存快照

不写 localStorage，刷新即消失；各功能产出时更新。

| 来源 | 写入字段 | 现有位置 |
|---|---|---|
| 简历解析 | `target_role / major / education / skills / projects / work` | `expertContextFromInputs()`、`renderParseResult()` |
| 洞察对齐 | `gaps / reading / materials / career_context` | `INSIGHT`（`workbench.html:1529`） |
| 定向学习 | `stacks[{name,why,step,link}] / note` | `lrGen()`（`workbench.html:1577-1606`） |
| 模拟面试 | `stage / 当前题 / qa / report.advice / anchors` | `IV`（`workbench.html:1617`） |
| 简历润色 | `diagnostics / polished 摘要` | `RP.diagnostics`（`workbench.html:1074`） |

`coachSend()` 改为发送：

```js
{
  message: msg.slice(0, 400),
  intent: structuredIntent,
  app_context: COACH_CTX,
  project: projectText,
  history: coachHist.slice(-6)
}
```

不再发送 `intent: msg.slice(0,120)`。

## 5. 意图设计与检索策略

优先级：`docs > job > interview > project > general`。

| 意图 | 触发词 | 检索源 | query 组成 | 输出重点 | 兜底 |
|---|---|---|---|---|---|
| `docs` | 文档、官方链接、资料、怎么学、看什么 | `learning_doc` + 固定链接表 | 问题 + stacks + gaps + role | `docs[]` | `learning_links.link_for()` |
| `job` | 岗位要求、JD、职责、技能要求、这个岗位要什么 | `job_info` | role + skills + gaps + 问题 | `evidence[]` | 通用岗位方向 |
| `interview` | 面试、这题、追问、报告、刚才回答、怎么答 | `job_info` + `interview_talk` | 问题 + stage + qa 摘要 + gaps | 引用当前题与建议 | 内置通用话术 |
| `project` | 我的项目、这个项目、我做的那个 | `job_info` + `learning_doc` | 项目技术栈 + 问题 | 引用项目事实 | 追问项目名 / 技术栈 |
| `general` | 其它 | 不检索或原规则 | — | 通用回答 | 本地规则引擎 |

说明：

- `project` 不新建索引，只做 query expansion。
- `interview` 复用 `hybrid.for_interview()` 双路，避免话术路被岗位词稀释。
- `docs` 的链接只从固定表取，未命中就显示“暂无官方链接”。

## 6. 后端改造清单

| 文件 | 改动 |
|---|---|
| `coach.py` | `INTENT_RULES` 增加 `docs / job / interview / project`；`_slots()` 从 `app_context` 抽技术词 |
| `agents/coach_graph.py` | `_intent_node` 输出结构化 `intent/slots`；`_retrieve_node` 按意图多路检索；`_answer_node` 传 `project/app_context/docs`；`_validate_node` 加事实闸门 |
| `llm.py` | 重写 `COACH_SYSTEM_PROMPT` 与 `TASKS['coach']`；扩 `CoachAnswer`：增加 `docs / evidence / trace` |
| `hybrid.py` | 新增 `LEARNING_KIND = "learning_doc"` 与 `for_learning()`，复用 `_retrieve / _rerank_rows` |
| `vector_store.py` | `MATERIAL_KINDS` 增加 `learning_doc` |
| `learning_links.py` | 增加 `links_for(stacks)` 批量查表 |
| `routers/common.py` | 如新增独立端点，扩 `ExpertContextRequest` 的 `intent / stacks / project` 字段；继续 `extra="forbid"` |
| `routers/expert.py` | `/api/expert/context` 的 `agent=coach` 支持多路；或新增 `/api/coach/ask` 一次完成编排 |
| `workbench.html` | `COACH_CTX`、结构化 `intent`、docs 卡片渲染、meta 显示意图与证据数；两份文件字节同步 |

## 7. 输出 schema 与事实闸门

扩 `CoachAnswer`（`llm.py:241` 附近）：

```json
{
  "answer": "...",
  "focus": ["..."],
  "docs": [{"title": "...", "url": "...", "why": "..."}],
  "evidence": [{"kind": "job_info", "title": "..."}],
  "trace": {"intent": "docs", "retrieved": 3, "docs_source": "fixed_table"}
}
```

闸门规则：

1. `docs[].url` 必须来自固定链接表，否则剔除。
2. `evidence[].title` 必须能在 `materials` 中找到，否则剔除。
3. 证据不足时固定话术：“当前向量库没有对应材料，我先按通用方向说明……”并追问一个具体问题。
4. `focus` 只在 `job / general` 的计划类问题出现，其它意图为空。
5. `answer` 不得复述公司名、地点、薪酬、样本原文数字。

## 8. Prompt 改造要点

`COACH_SYSTEM_PROMPT` 与 `TASKS['coach']` 从“直接回答该补什么、怎么练”改为按意图分支：

- `docs`：只给 `payload.docs` 里的官方入口，不生成 URL；
- `job`：只引用 `job_info` 证据，不说薪资 / 录用；
- `interview`：引用 `payload.app_context.interview` 的当前题与报告建议；
- `project`：引用项目里的技术栈 / 动作 / 结果，不泛化；
- `general`：给通用但具体的动作，不制造焦虑；
- 信息不足先追问一项，不编造。

## 9. 会话回流与隐私

每轮回答后，只把结构化摘要写回 `COACH_CTX`：

```js
{ q, intent, evidence_titles, answer_summary, at }
```

- 不写用户原话到服务端，不写 localStorage。
- 服务端 `_THREADS` 继续只存摘要，TTL 30 分钟。
- `/api/coach/delete` 同时清除 `COACH_CTX` 摘要。
- 外发前仍走 `llm.assert_outbound_safe()`。
- 云端不可用时保留本地规则兜底，但 meta 区必须显示“本地规则”，禁止静默降级。

## 10. 分阶段实施

### P0：修截图问题，不建新索引

- `COACH_CTX` 建立与回填；
- `project` 字段透传；
- `docs` schema + 前端 docs 卡片；
- 意图分流与 prompt 改写；
- 官方链接用 `learning_links.link_for()` 兜底。

完成后：用户问“学习文档和我这个项目”应返回项目相关解释 + 官方文档入口，不再出现“本周动作”。

### P1：补学习文档检索

- `vector_store.MATERIAL_KINDS` 增加 `learning_doc`；
- `hybrid.for_learning()` 接入；
- 管理员导入官方文档摘要切片；
- `docs` 意图走 `learning_doc` 检索 + 固定链接表双保险。

### P2：增强与验收

- 会话内临时索引（默认关闭）；
- 五类意图的 e2e 用例；
- 真实 SLO；
- 全量回归与 HTML 同步。

## 11. 测试与验收标准

### 单测

- 意图分流：五类意图各至少一条用例；
- schema 校验：`docs / evidence / trace` 字段齐全；
- URL 白名单：模型编造 URL 被剔除；
- `project` 透传：项目技术栈进入检索 query；
- 外发闸门：C 级字段仍被拦截。

### e2e

1. “能否给我一点学习文档和我这个项目” → 项目解释 + 官方文档入口，无“本周动作”。
2. “这个岗位要求什么” → 回答带 `job_info` 证据标题。
3. “刚才面试我答得怎么样” → 能引用 `IV.qa` 与报告建议。
4. “这段学习顺序为什么这样排” → 能引用 `learning.stacks` 与 `INSIGHT.gaps`。
5. “一般怎么准备面试” → 走 `interview_talk`，不编造用户经历。

### 全局

- `run_all.py --skip-e2e` 全过；
- 两份 `workbench.html` 字节一致且 JS 语法通过；
- 向量库查不到用户简历原文或对话原文；
- 真实 SLO 不退化。

## 12. 明确不做的事

- 不把用户简历 / 对话原文写进 Qdrant 或任何共享向量库；
- 不让模型自己生成官方文档 URL；
- 不把“本周动作”作为所有辅导回答的固定尾巴；
- 不在用户未确认时启动会话内临时索引；
- 不在本方案阶段改业务代码。
