# 专家 Agent 与 RAG · 实现逻辑详解

> 面向结课讲解：把"专家 Agent 怎么组织、怎么执行、RAG 怎么接进去"讲到能画出图、能说出每一步在干什么的程度。
> 所有细节均来自源码逐行核实，括号内为文件与行号。

---

## 〇、先记住一句话

> **Agent 负责流程控制（状态图），RAG 负责证据供给（工具），大模型只负责在证据约束下生成。**

三者通过 `materials`（检索片段）这个数据结构串起来：
```
用户问题 + 岗位字段
   → 状态图的 retrieve 节点调用检索工具
   → tools.py → hybrid.py → search() 双路召回
   → materials 片段写回 state
   → generate 节点把 materials 拼进 prompt
   → validate 节点校验 + 事实闸门
   → 结构化输出
```

**RAG 不是独立服务、不是单独页面**——它藏在状态图的一个节点里，这就是讲解时最该讲清的"结合点"。

---

## 一、四层结构（从外到内）

| 层 | 文件 | 作用 |
|---|---|---|
| ① 路由入口 | `routers/expert.py` | `POST /api/llm`，解析 task 六选一，做 PII 扫描、取身份、取用户自带 API |
| ② 分发器 | `agents/dispatch.py` | 把 `(task, payload, connection, sub)` 映射到对应图入口，负责降级 |
| ③ 状态图 | `agents/*_graph.py` | 节点 = 函数，边 = 数据流；控制检索、生成、校验的顺序与回环 |
| ④ 工具层 | `agents/tools.py` | 5 个 `@tool` 薄封装：检索 ×2、外发闸门、结构化校验、审计 |

**为什么要分四层**（讲解时的答案）：路由层不懂 Agent，Agent 不懂 HTTP，工具层不懂业务——加一层分发器是为了"图失败不影响主流程"，加一层工具是为了"检索逻辑只写一次，四张图共用"。

---

## 二、第①层：请求怎么进来

`routers/expert.py:169 llm_route()` 收 `LLMRequest`：
- `task` 是 `Literal` 六选一：`insight` / `coach` / `learning_path` / `interview_question` / `answer_feedback` / `report`
- `extra="forbid"`——多传字段直接 400，只回字段名（`routers/common.py:65-68`）
- 依次做：`privacy.scan_pii(payload)`（命中 403）→ `auth.identity(token_from(request))` → `user_llm.get(sub)`（解密用户自带 API，AES-GCM，明文只在内存）

然后调 `dispatch.run(task, payload, connection, sub)`。

---

## 三、第②层：分发器 dispatch.run（agents/dispatch.py:18-114）

### 3.1 框架开关与降级
```python
def run(task, payload, connection=None, sub=None):
    if framework() != "langgraph":
        return _legacy_with_scores(task, payload, connection)   # 缺依赖 → 固定链路
    try:
        return _graph_run(task, payload, connection, sub)
    except llm.LLMUnavailable:
        raise                                                   # 明确合规错误，交路由转码
    except Exception:
        return _legacy_with_scores(task, payload, connection)   # 图自身异常 → 静默降级
```
**关键设计**：只有 `LLMUnavailable`（合规/模型不可用）会向上抛；其它异常（状态/schema/端点不兼容）静默降级 legacy，保证"外部依赖不可用主流程不断"。降级路径也会补 `scores` / `score_summary`（L35-47），让前端在两种框架下拿到**同形状**结果。

### 3.2 task → 图入口映射表（L50-114）
| task | 图入口 | 附加动作 |
|---|---|---|
| `insight` | `insight_graph.run` | `_profile_insight` 画像回写 |
| `coach` | `coach_graph.run` | 透传 message/materials/app_context/project/docs |
| `learning_path` | `learning_graph.run` | 传 gaps/role/career_context |
| `interview_question` | `interview_graph.run_question` | **materials 按 kind 拆两路**：`job_materials` / `talk_materials`（L84-85）；stage 归一 0..3 |
| `answer_feedback` | `interview_graph.run_feedback` | `_profile_feedback` 画像回写 |
| `report` | `interview_graph.run_report` | `_profile_report` 画像回写 |
| 未知 task | `legacy_generate` | 保持 `UNKNOWN_TASK` 语义 |

**面试出题的两路拆分是重点**（L84-85）：前端一次检索返回混合 `materials`，分发器按 `m.get("kind")=="interview_talk"` 拆成岗位证据和话术证据，分别喂给图——这样图内不用再查库，且两路隔离不串味。

### 3.3 阶段归一化 `_stage_index`（L167-175）
`_STAGE_NAMES = ("自我介绍","项目追问","压力面","反问")`，支持中文名 / 数字串 / int，clamp 到 0..3。前端传阶段名或序号都能对上。

### 3.4 画像回写（L117-161）
`_profile_insight/_profile_feedback/_profile_report` 三个函数都包在 `try/except: pass` 里——**画像失败绝不影响生成主链路**。只写摘要：洞察写 role/skills[:12]/gaps[:8]，反馈写 feedback[:?]/skill[:40]，报告写 advice[:3] 拼成 120 字。

---

## 四、第③层：状态图结构（逐张讲）

### 4.0 状态契约（agents/state.py）
四个 TypedDict：`InsightState` / `CoachState` / `LearningState` / `InterviewState`，全部继承 `BaseState`（`task/error/trace/validated/data/provider/credential_scope/model`）。

**文件头红线注释（L3-7）**：TypedDict 只放阶段标识、检索摘要、校验后片段；**JD / 简历 / 回答原文不进 checkpointer**。这条约束决定了后面所有"截断到 N 字"的设计。

### 4.1 insight_graph（线性，L88-104）
```
START → extract_fields → retrieve → generate → validate → END
```
| 节点 | 函数 | 做什么 |
|---|---|---|
| extract_fields | `_extract_fields` L19-24 | payload 归一化，trace 记字段数 |
| retrieve | `_retrieve` L27-48 | **优先复用前端已检索的 materials**；为空才调 `retrieve_job.invoke()`；异常吞掉置空 |
| generate | `_generate` L51-70 | `structured_call("insight", ...)`；失败降级 `legacy_generate`；再失败抛 `LLMUnavailable` |
| validate | `_validate` L73-85 | 二次 `validate_output`，异常则 `validated=False`（不渲染坏数据） |

- `connection` 通过闭包 `make_gen(connection)` 注入节点（L116 的 lambda），**不写进 state**——避免凭据进 checkpointer。
- `compile()` 不传 checkpointer，`recursion_limit=6`。

### 4.2 coach_graph（唯一有条件回环，L257-271）
```
START → intent → retrieve → decide ─┬→ answer → validate → END
                    ↑               │
                    └────(retrieve)──┘   条件：evidence_enough==False
```
**边的代码**（L265-270）：
```python
g.add_edge(START, "intent")
g.add_edge("intent", "retrieve")
g.add_edge("retrieve", "decide")
g.add_conditional_edges("decide", route_after_decide,
                        {"retrieve": "retrieve", "answer": "answer"})
g.add_edge("answer", "validate")
g.add_edge("validate", END)
```
```python
def route_after_decide(state):                    # L159-160
    return "answer" if state.get("evidence_enough") else "retrieve"
```
`MAX_RETRIEVE_ROUNDS = 2`（L28）控制回环上限——证据不足最多再检索一轮，防止死循环。

**五个节点逐个说**：

1. **`_intent_node`（L43-61）**：调 `coach.route_intent(message, app_context)` 得本地规则意图（docs/job/interview/project/general/mixed）。非法意图归 `general`（L53-55）。trace 记 `intent/topics/slots/pii_redacted`。**原文只在本函数栈内存活**。

2. **`_retrieve_node`（L64-141）**——RAG 接入的主战场：
   - `rnd = 上一轮 retrieve_round + 1`（L76）
   - **前端已检索好的 materials 优先复用**（L71），图内只在为空时补查——避免重复检索
   - 按意图分路（L82-138）：
     - `docs` → `hybrid.for_learning(top_k=4, focus=message[:120], stacks=slots)`；链接走 `learning_links.links_for(slots)` 固定表
     - `mixed` → `hybrid.for_coach_mixed`（岗位补学 + 面试话术双路）
     - `interview` → `retrieve_interview.invoke()`（岗位 + 话术双路）
     - `job/project/general` → `retrieve_job.invoke()`；**project 只做查询扩展**（拼进 focus），不建用户索引、不写库（L127 注释）
   - 复合/项目意图还会按 slots + 用户技术栈查固定链接表（L98-102）

3. **`_decide_node`（L144-156）**：`intent in ("docs","general")` 直接 `enough=True`；其余 `len(mats)>=2 or rnd>=2`——证据够两条就停，或到上限强制停。

4. **`_answer_node`（L163-191）**：拼 payload（`history` 只取最后 6 条、`project[:600]`、`message[:400]`）→ `structured_call("coach", ...)` → legacy 降级。

5. **`_validate_node`（L200-254）**：Pydantic 校验 + 证据标题白名单 + 文档链接只用固定表（`learning_links.links_in_text(answer)` 从答案里找链接，只保留表里有的，L240-245）；trace 记 `docs_source="fixed_table"|"none"`。

**会话管理**（L304-313）：模块级 `_THREADS` + `threading.Lock`，TTL 1800s，`run()` 里清理过期 thread 并累计 turn；`delete_thread()` 清空；`compile()` 不传 checkpointer（会话是自己的内存字典）；`recursion_limit=12`。

### 4.3 learning_graph（线性 + 强清洗，L147-157）
```
START → retrieve → generate → validate → END
```
`_validate_node`（L104-144）是最严格的清洗节点：
- `note` 经 `_scrub` 去岗位编号、去 URL、限长 260
- `step` 规范化：`min(8,max(1,step))` 且 `max(step, prev)` 防止倒退
- `link = learning_links.link_for(name)`——**固定字典给官方文档链接，不让模型编 URL**
- `how/check` 过 `_clean_practice()`：命中"周次/课时/课程/书籍/机构/价格/证书/认证/考试/报名/购买/承诺/保证/URL"整条丢弃
- 无 materials 时追加 `_NO_EVIDENCE_NOTE`

### 4.4 interview_graph（三模式共用一张图，L398-412）
```
START → load_gaps → retrieve_dual → generate(mode) → validate → END
```
```python
def build_graph(connection=None, mode="question", project=""):
    g = StateGraph(InterviewState)
    g.add_node("load_gaps", _load_gaps)
    g.add_node("retrieve_dual", _retrieve_dual)
    gen = {"question": _gen_question, "feedback": _gen_feedback,
           "report": _gen_report}[mode]                 # 同一节点位，按 mode 换函数
    g.add_node("generate", lambda s: gen(s, connection, project))
    g.add_node("validate", lambda s: _validate(s, project))
    ...
```
**三个入口的入参摘要化**（L440-479）：
| 入口 | 关键约束 |
|---|---|
| `run_question` | `gaps=[]` 硬编码（L448）——**出题不接补学缺口**；`last_answer[:200]`；project 作闭包参数 |
| `run_feedback` | `question[:200]`、`answer[:400]`，只摘要 |
| `run_report` | qa 只留 `{q[:120], a[:120], scores, score_source}`（L470-473） |

**节点逻辑**：
- `_load_gaps`（L160-164）：gaps 截断 80 字、最多 8 条（注：出题时传进来的已是空数组）
- `_retrieve_dual`（L167-197）：`need_retrieve = (not job and not talk) or (task=="interview_question" and not talk)`；调 `retrieve_interview.invoke({... strict_talk:True})`；**话术路空则抛 `TALK_RETRIEVAL_EMPTY`**；检索只按岗位/项目事实，不按 gaps 召回
- `_gen_question`（L200-217）：stage 0/1 才把真实 project 写进 `_hints`，并注明"不得当成外部素材"
- `_validate`（L368-395）：按 data 的 key 选 schema 二次校验；report 必须过 `_guard_report()` 事实闸门，二次校验失败也不放行编造数字

**唯一用 checkpointer 的图**（L415-437）：
```python
app = build_graph(connection, mode, project).compile(checkpointer=_checkpointer())
out = app.invoke(state_in, config={"recursion_limit": 8,
                                   "configurable": {"thread_id": tid}})
```
`_checkpointer()` 是单例 `InMemorySaver()`（L151-156），`tid="iv-lg-"+uuid4().hex[:16]`，支持断点续跑。**score_summary 在 schema 校验之后才挂上**（L425-426），避免被 `extra="ignore"` 剥掉——分数是服务端算的，模型改不了。

---

## 五、第④层：RAG 怎么真正跑起来（agents/tools.py + hybrid.py）

### 5.1 工具层五个 @tool（薄封装原则）
`agents/tools.py` 文件头注释（L3-6）：**每个工具只做薄封装，内部实现仍是已验证的 hybrid / llm / privacy，不重写检索逻辑、不新增落盘、不放宽外发策略。**

| 工具 | 作用 | 关键设计 |
|---|---|---|
| `retrieve_job` L19-46 | 岗位路检索 | `materials_json` 有值就复用前端证据（L28-32），避免重复检索；异常返回 `source="degraded"` 空 materials |
| `retrieve_interview` L49-88 | 岗位+话术双路 | `job_json/talk_json` 前端已分好则直接合并（L71-73）；**gaps 只进岗位路**（docstring L54） |
| `check_outbound` L91-103 | 外发闸门 | 调 `llm.assert_outbound_safe()`，返回 `{safe:false, code}` |
| `validate_structured` L106-118 | 结构化校验 | 复用 `llm.SCHEMAS` 的 Pydantic 校验 |
| `audit_event` L121-128 | 审计 | 只写摘要到哈希链，`detail[:200]`，绝不写原文 |

### 5.2 RAG 完整执行链（hybrid.py）

**第一步：查询构造 `_intent_queries()`（L254-302）**
- 岗位路：`head(role+major) + skills + scene(experience[:90]+jds[:1]) + gap_txt + intent`
- 话术路（hint 以"面试"开头）：按 stage 给专属词——自我介绍→"开场 1 分钟 经历"；项目追问→"能力证明 最大困难 连环追问"；压力面→"施压 沉默 质疑 极端假设"；反问→"收尾 你还有什么想问的"
- **gaps 只进岗位路，绝不进话术路**（L278-279）——否则技术词稀释话术意图，过滤后话术路为 0。这就是"补学缺口不变成必问题"的技术落地。

**第二步：双路召回 `search()`（L127-203）**
```python
clean = user_jd.redact(q[:200])[0]        # 查询前置脱敏
if len(clean) < 2: raise InvalidQuery("QUERY_TOO_SHORT")
fetch = min(10, k*2)
sparse = rag_store.query(clean, fetch)     # 稀疏：本地 TF-IDF
try:
    dense = vector_store.search(clean, fetch, scope="public")   # 稠密：BGE512
except Exception as exc:
    dense = {"hits": [], "backend": "unavailable:"+type(exc).__name__}  # 失败不中断
```
**稀疏路**（`rag_store.py`）：纯标准库，字符 2/3-gram + 技能本体 TF-IDF + 余弦；特征权重 `w:` 英文token / `b:` 中文2-gram(1.0) / `t:` 3-gram(0.6) / `s:` 技能本体(2.0)；落盘只有 AES-GCM 密文。
**稠密路**（`vector_store.py`）：BGE `bge-small-zh-v1.5` 512 维，`normalize_embeddings=True`；纯 REST 调 Qdrant，每次请求前 `outbound_guard.validate_endpoint()` 锁定出站；不可达时降级本地内存余弦索引。

**第三步：RRF 融合 `_rrf()`（L87-125）**
- 去重键 `(source_id, title, text[:60])`，**不依赖 chunk_id**
- 每路按名次累加 `1/(k+rank)`，`k=RRF_K=60`
- 记录 `sparse_rank/dense_rank/score`、`channels`、`forbidden_claims`

**第四步：分级过滤（L147-163）**
默认只允许 D 级公开数据；**C 级用户数据若出现在 dense 通道一律剔除**（L155），防止用户文本外溢；C 级打 `user_data_local_only=True`。

**第五步：确定性精排 `_rerank_rows()`（L315-332）**
```python
cover = len(terms & all_terms) / (len(all_terms) or 1)          # 词项覆盖率
dual = 1.0 if len(row["channels"]) >= 2 else 0.0               # 双通道一致
rrf_norm = min(1.0, row["rrf_score"] / 0.1)                    # 融合分归一
rank_score = max(0.0, 1.0 - (best_rank-1)/max(1, fetch_size-1))# 召回名次
rerank_score = 100 * (w_cover*cover + w_dual*dual + w_rrf*rrf_norm + w_rank*rank_score)
```
三套固定权重（L44-49）：
- 岗位：`cover 0.60 / dual 0.25 / rrf 0.15 / rank 0.0`
- 话术：`cover 0.45 / dual 0.0 / rrf 0.15 / rank 0.40`（更看重话术本身的相关名次）
- 学习：`cover 0.55 / dual 0.20 / rrf 0.15 / rank 0.10`

**完全确定性、可复现、无模型调用**——这是"可解释性"的核心论据。

**第六步：返回可核查的 trace（L172-203）**
`comparison` 给出 `sparse_hits/dense_hits/fused_candidates/overlap/jaccard/grade_filtered/rrf_k`；`backends` 如实标 `dense` 是否 unavailable；`scope.forbidden_claims` 列出禁止推断的内容。讲解时可以说："我把两次召回的结果和融合过程都返回给前端了，不是黑盒。"

### 5.3 面试专用双路 `for_interview()`（L449-499）
```python
job_ctx  = _retrieve(payload, top_k, "interview_expert/job", JOB_KIND, JOB_RERANK_WEIGHTS, ..., gaps=gap_list)
talk_ctx = _retrieve(payload, top_k, "interview_expert/talk", TALK_KIND, TALK_RERANK_WEIGHTS, ..., hint="面试 常见问法 应答结构 追问")
# 注意 talk_ctx 调用没传 gaps —— 话术路天然隔离
materials = job_ctx["materials"] + talk_ctx["materials"]
```
**兜底策略的分场景设计**（L466-470）：
- `strict_talk=True`（出题路）：话术检索为空就留空，由路由报 `TALK_RETRIEVAL_EMPTY`，**绝不用内置通用话术冒充证据**
- `strict_talk=False`（辅导路）：保留 `_builtin_talk_materials()` 3 条通用话术，避免非出题场景整体不可用

trace 里还有 `gaps_in_job_query` / `talk_source`（none|builtin_generic|index）两个字段，可核查 gaps 有没有漏进话术路。

---

## 六、生成节点怎么调用模型（agents/models.py:65-116）

```python
def structured_call(task, system_prompt, schema, payload, connection, ...):
    ...
    llm.assert_outbound_safe(payload)                       # L85 闸门不绕过
    model = build_chat_model(cred)                           # ChatOpenAI, max_retries=1
    model = model.with_structured_output(schema, method="json_schema")  # L91 服务端强约束
    temperature = {"learning_path":0.0, "insight":0.25}.get(task, 0.4)  # L87-88
    out = model.invoke(messages)
    data = llm.validate_output(task, out)                    # L104 二次校验
    note_qwen_call(True)
```
**三层约束叠加**：外发闸门（数据能不能出去）→ JSON Schema 强约束（服务端限制输出结构）→ Pydantic 校验（结构对不对）。任何一层失败都不会拿到坏数据。`model_requested` 标志（L82/113-115）确保闸门/配置异常不污染端点可用性状态。

---

## 七、一条完整执行过程（以"模拟面试出题"为例，照着讲）

1. 前端 `POST /api/llm`，`task=interview_question`，payload 含 role/stage/mode/materials/project/last_answer
2. 路由 `llm_route`：`scan_pii` → `auth.identity` → `user_llm.get(sub)` 解密自带 API
3. `dispatch.run` → `_graph_run` → 按 `kind` 把 materials 拆成 `job_materials`/`talk_materials`，stage 归一 0..3
4. `interview_graph.run_question`：构造 state（`gaps=[]`、last_answer[:200]），`tid="iv-lg-"+uuid`
5. `app.invoke(state, config={thread_id:tid, recursion_limit:8})`，`compile(checkpointer=InMemorySaver())`
6. 节点 `load_gaps`：gaps 截断到 80 字/8 条（此题实际为空）
7. 节点 `retrieve_dual`：若 job/talk 都已由前端传来则复用；否则调 `retrieve_interview` 工具 → `hybrid.for_interview` 双路检索 → RRF + 精排；`strict_talk=True` 时空话术直接报错
8. 节点 `generate`（`_gen_question`）：stage 0/1 才把真实 project 写进 hints；调 `structured_call("interview_question", ...)` → 闸门 → JSON Schema → `InterviewQuestion` schema
9. 节点 `validate`：`llm.SCHEMAS["interview_question"].model_validate(...)` 二次校验
10. `_run` 收到 out：`wrap_result` 补 `framework="langgraph"/graph="interview"/thread_id`
11. `dispatch` 做画像回写（try/except 吞异常）；路由返回 `{ok:true, data, ...}`
12. 前端渲染题目，用户回答后走 `answer_feedback`（同一张图、换 generate 函数），最后 `report` 汇总时 `summarize_scores` 只用 model 分

---

## 八、讲解时的"实现逻辑"金句（背下来直接用）

1. **"RAG 不是独立模块，是状态图 retrieve 节点上的一个工具调用。"**
2. **"节点是函数，边是数据流；图只控制顺序和回环，不管检索和生成。"**
3. **"检索走两条路：本地 TF-IDF 和 BGE 向量，RRF 融合后按固定权重精排，完全可复现。"**
4. **"补学缺口不进面试——技术上靠 gaps 只进岗位路、不进话术路实现。"**
5. **"只有需要回环的辅导图加了条件边（最多 2 轮），只有需要续面的面试图用了 checkpointer——不为炫技给每张图加复杂度。"**
6. **"凭据通过闭包注入节点，不写进 state，所以不会落进 checkpointer。"**
7. **"模型输出过三道闸：外发闸门、JSON Schema 强约束、Pydantic 校验。"**
8. **"检索过程可核查：comparison 字段返回两路命中数、重合度、过滤数，不是黑盒。"**

---

## 九、老师追问速答

| 追问 | 答法 |
|---|---|
| 为什么用 LangGraph 而不是直接 if-else？ | 需要条件回环（辅导证据不足再检索）和断点续跑（面试 thread_id）时才值得上图；其余图是线性的，但统一在图里便于追踪 trace |
| 为什么四张图只有一张有回环？ | 只有辅导需要"证据不够再查一轮"；其它任务检索一次就够，加回环只会增加不确定性 |
| RAG 和微调怎么选？ | 选 RAG：知识可更新、来源可追溯、无需训练；这个场景要的是"有证据的回答"不是"记住知识" |
| 为什么混合检索？ | 向量对专名/数字不准，TF-IDF 补盲区；RRF 是经典的排名融合，不需要调相似度阈值 |
| 精排权重怎么定的？ | 岗位重词项覆盖（0.60），话术重相关名次（rank 0.40）；固定权重保证可复现、可解释 |
| 检索不到怎么办？ | 分场景：出题严格失败（TALK_RETRIEVAL_EMPTY），辅导用内置通用话术；稠密路失败自动只用稀疏路 |
| 为什么 materials 优先复用前端的？ | 前端在 /api/expert/context 已经检索过一次，图内复用避免重复查库，也保证出题和展示用的是同一份证据 |
| 怎么保证用户数据不外发？ | 查询前置脱敏；外发闸门按 PII 正则 + C 级字段名拦截；C 级不允许进 dense 通道；凭据只存密文 |
| 分数会不会被模型改？ | 不会。`summarize_scores` 在 schema 校验后由服务端计算并挂上，且只用 `score_source=model` 的分 |
| 图失败怎么办？ | `dispatch.run` 捕获非 LLMUnavailable 异常，静默降级 legacy，并补齐同形状的 scores 字段 |

---

## 十、代码导航（讲解时翻文件用）

- 分发：`agents/dispatch.py:18` run、`:50` _graph_run、`:84-85` 两路拆分
- 状态：`agents/state.py` 四个 State + 文件头红线注释
- 辅导图：`agents/coach_graph.py:257` build_graph、`:159` route_after_decide、`:64` _retrieve_node
- 面试图：`agents/interview_graph.py:398` build_graph、`:415` _run、`:440` run_question
- 工具：`agents/tools.py:19` retrieve_job、`:49` retrieve_interview、`:91` check_outbound
- 检索：`hybrid.py:127` search、`:315` _rerank_rows、`:449` for_interview、`:278` gaps 隔离
- 生成：`agents/models.py:65` structured_call、`llm.py:354` assert_outbound_safe
