# 简历润色 Agent 编排落地方案

> 日期：2026-11-27  
> 性质：整合执行方案；本轮只新增方案文档，**不改代码**。  
> 触发：用户确认走路线 B 的受控形态——**agent 编排内容，代码生成 DOCX，事实闸门防止编造，agent 接入模板话术**。  
> 关键边界：模板话术采用“离线范式化切片”，**不进向量库、不污染事实库**。

> **落地状态（2026-11-27 16:xx）**：P0–P2 已实现并通过回归。
> - 新增 `layout_plan.py`：schema/白名单、四层闸门、item/section/整体分级回退、`layout_plan_to_fields()`。
> - `local_vlm.py`：`PolishOutput` 新增宽松承接的 `layout_plan`；深度编排 prompt 只在开关打开时注入。
> - `routers/resume.py`：润色接口新增 `deep_layout` 开关，响应新增 `layout_plan` / `layout_status`（`shadow`/`ok`/`fallback`）。
> - `routers/resume_templates.py`：导出请求新增可选 `layout_plan`，服务端重校验后拆段，失败回退确定性拆段。
> - 前端：`workbench.html` + `web/public/workbench.html` 字节同步，新增「深度编排」开关（默认关闭），计划仅内存保存。
> - 测试：`tests/layout_plan_test.py` 26 项通过；全量回归无新增 FAIL。
> P3（默认开启深度编排）暂不打开，待连续真实简历稳定后再切换默认值。

> **补充落地（2026-11-27 17:2x）**：模板层与技能层按分工收口，未触碰编排契约。
> - `tools/make_clean_template.py` 删除顶部 `add_table()`：三行普通段落 + 制表位承载姓名 / 求职意向 / 联系方式；
>   右上浮动 VML 文本框做 3.5×4.9cm 毕业照框（空框、浅灰提示、无图片 / 无个人信息）。
>   自检新增 `total_tables == 0`、`photo_frame`、槽位不变、A4；唯一 `default` 已重新生成入库。
> - 新增 `skill_text.py`：`normalize_skills()` 统一过滤 `...` / `……` / 无 / 暂无 / 未填写 / 纯标点 / 空白，
>   解析 `coerce_profile()`、润色 `_align_polish()`、导出 `routers/resume_templates.py` 三处共用；清洗后为空则整节隐藏。
> - 导出端仅在技能为空时，从用户自己的经历 / 项目 / 简介原文确定性抽取**白名单内、确实出现**的技术名词回填；
>   不读岗位 JD、不推断、不改写。原文没有技术名词则保持空节隐藏。
> - 分工边界：**顶部版式 / 毕业照框 = 模板代码；技能清洗 / 技术栈回填 = 闸门；agent 只组织合法事实；DOCX 仍由代码生成。**

> **模型接入口径修正（2026-11-27 18:1x）**：
> - 事实修正：服务端**默认没有 qwen**。当前 `llm.generate(connection=None)` 会尝试 `qwen_gate()` 兜底，但生产部署不带 `QWEN_API_KEY` 时该分支直接抛 `LLM_DISABLED_OR_KEY_UNVERIFIED`。所以“服务端 qwen 兜底”不是可用能力，先前“别偷偷走服务端 qwen”的假设应改为：**未配置即不可用，必须显式提示用户**。
> - 决策修正：不是移除本地模型，而是**线上 / 本地双模式并存**；线上（用户自带 API）为主，本地 Ollama 为降级/离线备用。
> - 交互修正：模式由**用户手动按钮选择**，不静默切换；只有用户显式勾选“API 失败时自动切本机”，才允许自动降级。
> - 详见第 15 节。

> **第 15 节落地状态（2026-11-27 18:3x）**：P0–P2 已实现，P3（图片）按能力边界明确提示、不假装支持。
> - 新增 `resume_llm.py`：4 个任务注册到既有 `llm.generate`；线上出网前去标识化（PII + 单位 / 学校名占位），
>   回包后在服务端原地回填，占位符不落盘、不进导出契约、不进审计；两种模式共用 `coerce / _align_polish / 事实闸门 / layout_plan`。
> - 服务端缺省仍是 `local`（兼容旧调用）；前端显式选 `api` 才会外发。API 失败仅在显式勾选 `auto_fallback`
>   时才切本地并回 `fallback_reason`。
> - **过渡阶段（2026-11-27 18:4x）**：`resume_llm.OWNER_API_ENABLED = True` 时，api 模式无用户自带 API
>   会走项目方服务端 qwen（`connection=None`，与用户凭证共用去标识化 / 外发闸门 / 逐次同意），
>   响应 `llm_status.api.credential = "owner"` 如实标注；前端明确显示「项目方 API（过渡）」。
>   **正式部署给终端用户时改为 `False`**：未配置个人 API 立即回 `USER_LLM_NOT_CONFIGURED`，
>   不再走任何服务端模型，恢复纯 BYOK。这是唯一开关，不需要改其他代码。
> - `/api/resume-polish`、`/api/local-vlm/extract` 新增 `model_mode / outbound_consent / auto_fallback`，
>   响应新增 `model_mode / fallback_reason / llm_status`；新增 `/api/resume/model-status` 供前端展示就绪状态。
> - P0 字段补齐：导出前 `skill_text.normalize_fields()` 清洗全部槽位的 `... / 无 / 纯标点`，
>   按模板真实槽位检查，内容全空回 `EMPTY_RESUME_FIELDS`，不生成空简历、不替用户补字。
> - 前端：模式按钮 / 就绪状态 / 逐次外发同意 / 自动降级勾选 / 失败时的「重试 · 切本机」按钮；两份 HTML 字节同步。
> - 测试：新增 `tests/resume_llm_test.py`，含过渡桥接（服务端凭证 / 标注 owner / 仍需外发同意）共 23 项通过；
>   全量回归无新增 FAIL。

---

## 1. 文档定位

本文档整合前几轮关于简历润色的最终决策，作为下一轮真正落地的统一依据。

与现有文档的关系：

| 文档 | 职责 |
|---|---|
| 《简历润色功能方案.md》 | 功能总设计：单模板、解析入口、导出边界 |
| 《简历润色效果改进方案.md》 | 内容效果诊断：回退阈值、事实令牌、话术卡接线 |
| 《简历模板排版改进方案.md》 | 排版层：A4 模板、列表分段、真名链路、结构化子字段 |
| **本文档** | **最终整合方案：新增受控编排层，把 agent、话术、事实闸门、DOCX 渲染串成一条可执行链路** |

> 口径更新：旧方案里“绝不新建 agent”的表述，在本方案中限定升级为：  
> **不新建重型 LangGraph 图、不让视觉模型生成 DOCX、不让 agent 自由操控 Word；只新增一个轻量内容编排层。**

---

## 2. 已确认的最终决策

| 层 | 决策 | 载体 | 明确不做 |
|---|---|---|---|
| **排版层** | 唯一默认 DOCX 模板负责版式 | `default.docx` + `docx_template.py` | 不让 agent 生成 DOCX；不做多模板选择 |
| **素材层** | 其他模板/优秀简历只作话术素材 | `data/resume_template_import/`、话术源文本 | 不作为导出模板；不进事实库 |
| **话术层** | 离线范式化切片，生成无实体无数字骨架卡 | `phrase_cards.py` / `cards.json` | 不进向量库；不切片整段真实经历 |
| **编排层** | agent 只输出内容组织计划 | 结构化 `layout_plan` JSON | 不输出 Word；不创造事实 |
| **事实层** | 所有内容必须可回溯原始字段 | 事实账本 + 事实闸门 | 不新增实体、数字、技能、奖项 |
| **渲染层** | 代码按计划填充 DOCX | `docx_template.render()` | 不让模型控制字体、间距、分页 |
| **隐私层** | 真名链路直通，不落盘不外发 | 内存处理 + `no-store` | 不做“某单位/某学校”脱敏还原链路 |

---

## 3. 当前项目状态

截至 2026-11-27 16:08，项目已具备以下基础：

1. **默认模板已收敛**
   - 唯一 `default.docx` 由代码从零生成，A4 尺寸、顶部非表格身份行 + 右上毕业照框、零空段落、零 Word 表格。
   - `docx_template.py` 已支持列表字段按条目复制段落。

2. **真名链路已打通**
   - 已删除“某单位/某学校”脱敏-还原链路。
   - 画像、润色、导出三处一致使用真实单位名。

3. **结构化拆段已落地**
   - 导出边界已把教育原文拆成时间/学校专业/排名/课程。
   - 技能、荣誉、简介已在导出时按条目或句子拆分。

4. **话术卡库已有基础**
   - `phrase_cards.py` 已有内置卡、入库闸门、`match()`、`format_examples()`、`extract_from_text()`。
   - `routers/phrase_cards.py` 已有管理员提取/保存/启停/删除入口。
   - `/api/resume-polish` 已做话术匹配并注入 prompt，当前返回 `phrases_used`。

5. **当前缺口**
   - 现有 `PolishOutput` 只有 `polished / diagnostics / note`，没有明确的“内容编排计划”。
   - 当前话术只是提示词示范，agent 没有显式声明 `used_cards`。
   - 当前导出拆分是确定性规则，不是 agent 编排结果。
   - 事实闸门发生在润色之后，但没有逐条 `source_ref` 级校验。

---

## 4. 总体链路

```text
旧简历解析
  ↓
结构化字段标准化
  ↓
构建事实账本 fact_ledger
  ↓
模板话术离线范式化 → phrase_cards 召回
  ↓
agent 输出 layout_plan（内容编排计划）
  ↓
事实闸门 / 话术隔离闸门 / 结构闸门
  ↓
layout_plan → DOCX fields
  ↓
docx_template.render() 生成 DOCX
  ↓
diagnostics 回流洞察对齐
```

三类角色必须严格分离：

- **agent**：决定“内容怎么组织、怎么拆、怎么排序、套什么句式骨架”；
- **代码**：决定“字体、表格、段落、页边距、分页、DOCX 文件”；
- **闸门**：决定“这次结果能不能用，不能用就回退”。

---

## 5. 模板话术：离线范式化切片

### 5.1 核心定义

模板话术切片不是把优秀简历整段切进向量库，而是：

> 从模板/优秀简历中抽取“写法骨架”，把真实单位、学校、项目、数字、技术名全部换成占位符，形成独立话术卡。

一句话：

> **切的是写法，不是经历；切的是句式，不是事实。**

### 5.2 素材来源

- `data/resume_template_import/` 中的历史模板/优秀简历；
- `.templates/phrases/sources/default_source.txt`；
- 管理员粘贴的简历文本；
- 后续管理员审核通过的自定义卡。

### 5.3 处理流程

```text
模板/优秀简历文本
  ↓
按句/按行切分
  ↓
实体替换：学校、公司、项目名 →〔某单位〕/〔专名〕
  ↓
数字替换：日期、百分比、排名 →〔指标〕
  ↓
技术名替换：英文技术栈 →〔技术栈〕
  ↓
通过 _clean_card() 闸门
  ↓
生成候选卡
  ↓
管理员确认后写入 cards.json
```

### 5.4 存储边界

一期：

- 使用 `phrase_cards.py` 的独立 JSON 存储；
- 按 `section / tag / type / score` 做标签匹配；
- **不进向量库**；
- 不进 `rag_store`；
- 不进 `job_profile`；
- 不进洞察/面试/辅导链路。

二期如需扩展：

- 可建独立 `phrase_cards` 向量索引；
- 只允许索引无实体骨架；
- 与岗位库、研究库、用户简历事实库物理隔离；
- 召回结果只能作为表达范式，不能作为事实来源。

---

## 6. Agent 内容编排契约

### 6.1 新增结构化输出

在不破坏现有 `polished` 字段的前提下，新增可选 `layout_plan`。

建议结构：

```json
{
  "version": "layout_plan_v1",
  "sections": [
    {
      "key": "education",
      "mode": "lines",
      "items": [
        {
          "text": "2023.09-2027.06",
          "source_ref": "education_detail",
          "used_cards": []
        },
        {
          "text": "洛阳理工学院 · 物联网工程",
          "source_ref": "education_detail",
          "used_cards": []
        }
      ]
    },
    {
      "key": "projects",
      "mode": "bullets",
      "items": [
        {
          "text": "基于〔技术栈〕搭建〔功能〕，覆盖〔环节〕",
          "source_ref": "project_context[0]",
          "used_cards": ["builtin_skill_02"]
        }
      ]
    }
  ],
  "diagnostics": []
}
```

### 6.2 section 白名单

仅允许以下章节：

- `summary`
- `education`
- `certificates`
- `projects`
- `experiences`
- `skills`

### 6.3 mode 白名单

仅允许：

- `paragraph`：整段；
- `lines`：拆成多行；
- `bullets`：逐条成段。

### 6.4 source_ref 白名单

必须来自解析字段或润色输入字段：

- `summary`
- `education_detail`
- `certificates[i]`
- `honors[i]`
- `skills`
- `projects[i]`
- `experiences[i]`
- `target_role`

不允许：

- 凭空字段；
- 话术卡里的实体；
- 岗位 JD 里的技能；
- 其他项目里的经历。

### 6.5 agent 允许动作

- 拆分一整段为多行；
- 调整条目顺序；
- 把内容归入正确章节；
- 用话术卡骨架改写表达；
- 把口语表达改书面表达；
- 原文事实不变的前提下合并同义重复。

### 6.6 agent 禁止动作

- 新增公司、学校、项目、职位；
- 新增数字、日期、百分比、排名；
- 新增技能、证书、奖项；
- 把“参与/协助/了解”升级成“主导/精通/负责”；
- 把岗位 JD 的能力写成用户已有能力；
- 复用话术卡中的具体名词；
- 自己生成 DOCX 或样式参数。

---

## 7. 事实闸门设计

事实闸门分为四层，全部在 DOCX 渲染前执行。

### 7.1 结构闸门

检查：

- `version` 是否合法；
- `section` 是否在白名单；
- `mode` 是否在白名单；
- `source_ref` 是否存在；
- `text` 是否为空或超长；
- `used_cards` 是否为合法卡片 ID；
- item 数量是否超过上限。

不合法 → 该 item 回退原文。

### 7.2 事实覆盖闸门

对每个 `source_ref` 取原文，构建事实令牌：

- 数字；
- 日期；
- 百分比；
- 英文技术名词；
- 引号专名；
- 真实单位名；
- 项目名；
- 技能名；
- 奖项名。

要求：

- 原文事实必须全部出现在输出中；
- 输出不得出现原文没有的新事实；
- 允许表达变短，但不允许事实缺失；
- 允许同义改写，但不允许实体替换。

### 7.3 强度闸门

禁止强度升级：

| 原文表达 | 禁止升级为 |
|---|---|
| 了解 / 接触 | 精通 / 掌握 |
| 参与 / 协助 | 主导 / 独立负责 |
| 学习 / 练习 | 落地 / 交付 |
| 帮助整理 | 负责搭建 |

这类问题不一定是新事实，但属于语义夸大，必须拦。

### 7.4 话术隔离闸门

检查：

- 话术卡必须是无实体无数字骨架；
- `used_cards` 必须真实存在且启用；
- 生成文本不能带入卡片 note；
- 卡片槽位只能从 `source_ref` 对应原文取值；
- 卡片里的示例词不能被当成事实写入。

### 7.5 失败回退策略

按粒度回退：

1. 单 item 失败 → 用原文字段填充该 item；
2. 单 section 失败 → 整个 section 回退当前确定性拆段；
3. 整体计划失败 → 回退当前 `polish()` 结果；
4. 当前 `polish()` 也失败 → 回退用户原始输入；
5. 审计只记录错误码，不记录原文或差集内容。

---

## 8. DOCX 渲染设计

### 8.1 新增转换层

新增一个纯函数：

```text
layout_plan_to_fields(layout_plan, polished, source_fields) → docx fields
```

职责：

- 把 `layout_plan.sections[].items[].text` 转成对应字段列表；
- 保持 `docx_template.render()` 的输入契约不变；
- 不自己写 Word；
- 不改样式。

### 8.2 字段映射

| plan section | DOCX field | 是否列表 |
|---|---|---|
| `summary` | `summary` | 是 |
| `education` | `education` | 是 |
| `certificates` | `certificates` | 是 |
| `projects` | `projects` | 是 |
| `experiences` | `experiences` | 是 |
| `skills` | `skills` | 是 |

复用现有 `docx_template.LIST_FIELDS` 和 `_expand_list_fields()`。

### 8.3 样式边界

agent 不允许指定：

- 字体；
- 字号；
- 颜色；
- 页边距；
- 表格列宽；
- 分页；
- 段前段后；
- 行距。

这些全部由 `default.docx` 和 `docx_template.py` 决定。

### 8.4 与现有确定性拆段兼容

现有导出边界的：

- `_split_education()`
- `_split_lines()`

保留为 fallback：

- 有合法 `layout_plan` → 优先用计划；
- 无计划或计划失败 → 继续现有确定性拆段。

这样不会出现“agent 一出错，导出就坏”。

---

## 9. 接口与前端改动

### 9.1 润色接口

`/api/resume-polish` 响应新增：

- `layout_plan`
- `layout_status`: `ok` / `fallback` / `shadow`
- `phrases_used` 保留

现有字段：

- `polished`
- `diagnostics`
- `note`

全部保持不变。

### 9.2 导出接口

`/api/resume-export` 请求新增可选字段：

- `layout_plan`

服务端必须重新校验，不信任前端传来的计划。

### 9.3 前端

前端只需最小改动：

- 内存保存 `RP.layoutPlan`；
- 不写 `localStorage`；
- 导出时随请求带上；
- 增加“深度编排”开关，默认关闭；
- 影子阶段可在控制台查看计划，不影响正式导出。

---

## 10. 分阶段落地顺序

### P0：影子模式

目标：不改导出，只看 agent 是否能产出合法计划。

内容：

- 新增 `layout_plan` schema；
- 新增 prompt；
- 润色接口返回计划；
- 事实闸门只输出报告；
- 导出仍走旧链路。

验收：

- 同输入能稳定产出合法计划；
- `source_ref` 全部可回溯；
- 无新增事实；
- 当前导出结果不变。

### P1：受控渲染

目标：让计划真正影响导出。

内容：

- 新增 `layout_plan_to_fields()`；
- 支持 `paragraph / lines / bullets`；
- 支持教育、技能、荣誉、简介拆段；
- 失败自动回退旧链路。

验收：

- 教育四行分明；
- 技能、荣誉逐条；
- 项目、经历逐条；
- 单位名为真名；
- 无新增事实。

### P2：话术增强

目标：让 agent 真正用上模板话术。

内容：

- 按章节召回话术卡；
- 输出 `used_cards`；
- 校验卡片合法性；
- 记录话术采纳情况；
- 管理后台可把历史素材抽成卡片。

验收：

- 每次润色至少召回 2–3 张相关卡；
- 输出能说明用了哪些卡；
- 卡片内容不进入事实字段；
- 凭空新增实体/数字仍被拦。

### P3：默认启用

目标：稳定后默认开启。

内容：

- “深度编排”默认开启；
- 保留关闭开关；
- 保留 fallback；
- 文档同步。

验收：

- 全套测试无新增 FAIL；
- 真实简历重走链路效果稳定；
- 连续 3 次生成结构一致。

---

## 11. 测试清单

### 11.1 单元测试

新增或扩展：

- `layout_plan` schema 合法/非法用例；
- `source_ref` 可回溯用例；
- `used_cards` 合法性用例；
- 事实覆盖通过/失败用例；
- 强度升级拦截用例；
- 单 item 回退用例；
- 单 section 回退用例；
- 整体回退用例；
- `layout_plan_to_fields()` 字段映射用例；
- DOCX 列表展开用例。

### 11.2 集成测试

用同一份 `测试简历.pdf` 走：

```text
解析 → 润色 → plan 校验 → DOCX 导出
```

断言：

- 顶部双栏；
- 单位名为真名；
- 无“某单位/某学校”；
- 教育四行分明；
- 技能、荣誉、项目逐条成段；
- 简介按句成段；
- 响应 `no-store`；
- `phrases_used` 与 `used_cards` 一致。

### 11.3 回归测试

- `run_all.py --skip-e2e`；
- 当前基线：29 PASS / 1 FAIL（遗留 `zy_jtbd` 学历硬阻断）/ 1 SKIP；
- 不得新增 FAIL；
- 两份 `workbench.html` 保持字节一致。

---

## 12. 文件落点

下一轮实际落地时预计涉及：

| 文件 | 改动 |
|---|---|
| `local_vlm.py` | 新增 `LayoutPlan` schema、编排 prompt、结构化输出 |
| `routers/resume.py` | 接收/校验 plan、事实闸门、响应新增字段 |
| `routers/resume_templates.py` | `layout_plan_to_fields()` 或等价转换 |
| `docx_template.py` | 尽量不改，复用现有渲染能力 |
| `phrase_cards.py` | 卡片元数据扩展：section / source / score 可选 |
| `routers/phrase_cards.py` | 管理端提取与确认流程完善 |
| `workbench.html` / `web/public/workbench.html` | 深度编排开关、plan 展示、保持同步 |
| `tests/*` | 新增 schema、闸门、渲染、回退测试 |

> 本轮不修改上述文件，只列落点。

---

## 13. 明确不做

- 不让 agent 生成 DOCX；
- 不让 agent 自由操控 Word；
- 不让视觉模型照截图猜版式；
- 不新建重型 LangGraph 图；
- 不把优秀简历整段切片进向量库；
- 不把模板话术当事实来源；
- 不恢复“某单位/某学校”脱敏还原链路；
- 不把岗位 JD 里的能力写成用户已有能力；
- 不用“长度变短”判断润色失败；
- 不牺牲当前稳定导出链路。

---

## 14. 一句话结论

> **模板话术做离线范式化卡片，不进事实向量库；agent 只输出带 `source_ref` 的内容编排计划；事实闸门确认不编造后，代码把计划渲染成 DOCX。**

这条链路既兑现了“模板话术”的价值，又守住“只润色不编造”的红线。

---

## 15. 模型接入：线上 / 本地双模式 + 用户手动切换

### 15.1 口径修正

先纠正上一版方案里的一个错误假设：

- 我此前说“不要偷偷走服务端 qwen”，隐含假设是服务端默认带一个 qwen 兜底；
- 实际上**服务端默认没有 qwen**。当前 `llm.generate(connection=None)` 虽会尝试 `qwen_gate()` 分支，但生产部署没有 `QWEN_API_KEY` 时它会直接抛 `LLM_DISABLED_OR_KEY_UNVERIFIED`，并不存在稳定可用的服务端兜底；
- 你当前使用的 qwen 是你自己部署/配置的，部署到服务器后主链路仍然走**用户自己在个人中心配置的 API**。

所以本节的结论不是“去掉本地、只走 API”，而是：

> **线上模式（用户自带 API）为主，本地模型保留为降级/离线备用，两种模式由用户按钮手动选择。**

### 15.2 两种模式定义

| 模式 | 模型来源 | 定位 | 数据流向 |
|---|---|---|---|
| **线上模式（默认）** | 用户在个人中心配置的大模型 API | 主力，效果最好 | 去标识化后经用户自己的 API 外发 |
| **本地模式** | 本机 Ollama / `local_vlm.py` | 降级 + 离线 + 隐私优先场景 | 全本地，不出网 |

两种模式共用同一套下游：

```text
模型输出原始 JSON
  → 同一套 schema 校验（ResumeExtract / PolishOutput / LayoutPlan）
  → 同一套 coerce / 事实闸门 / 话术闸门
  → 同一套 layout_plan_to_fields()
  → 同一个 docx_template.render()
```

也就是说：**换的只是“谁来产出 JSON”，不是“产出后怎么处理”。** 闸门、话术、编排契约、DOCX 渲染完全复用，不维护两套逻辑。

### 15.3 用户手动切换

前端在润色页新增一个明确的模式切换：

```text
模型模式：[ 用户 API ]  [ 本机模型 ]
```

规则：

1. **默认选中“用户 API”**，但只有用户已配置个人 API 时才是可用态；
2. 用户手动切换，不因某次失败静默改选；
3. 切换只影响本次润色/解析/编排，不写 `localStorage`，不留简历正文；
4. 两种模式各自显示就绪状态：
   - 用户 API：是否已配置、是否通过连通性探测；
   - 本机模型：Ollama 是否在线、模型是否已拉取（复用 `local_vlm.status()`）。
5. 图片简历单独提示：
   - 用户 API 模型不支持 vision → 提示改用 PDF / DOCX / 粘贴文本，或切本机模型；
   - 本机模型已就绪 → 图片走本地视觉链路。

### 15.4 降级策略（用户可控）

不允许“悄悄降级”。分三档：

| 情况 | 行为 |
|---|---|
| 用户选“用户 API”，但未配置 / 配置无效 | 直接提示“请先在个人中心配置 API，或切换到本机模型”，**不自动切本地** |
| 用户选“用户 API”，调用失败（超时 / 限流 / 格式错） | 明确报错 + 两个按钮：`重试` / `切换到本机模型` |
| 用户显式勾选“API 失败时自动使用本机模型” | 才允许自动降级，且响应里必须标记 `model_mode=local` 和 `fallback_reason` |

同理：

- 用户选“本机模型”但 Ollama 不可用 → 提示启动本机模型或切到用户 API，不静默走线上。

### 15.5 简历专用 API 通道

线上模式不能简单复用普通 `/api/llm`，原因和做法：

1. `llm.assert_outbound_safe()` 会拦 `resume_text` / `raw_text` / `ocr_text` 和 PII 字段；
2. 所以走**简历专用通道**：新增 `resume_llm.py` 适配层，用 `llm.generate(task, payload, connection)`，但 payload 只放去标识化字段；
3. 注册 4 个任务：`resume_extract_text`、`resume_extract_image`、`resume_polish`、`resume_layout_plan`；
4. 复用现有 `agents.models.structured_call()` 的 schema 校验思路；
5. **不全局放开 `ALLOW_CLOUD_FOR_USER_DATA`**，只在这条专用通道内按字段白名单外发。

本地模式则直接调 `local_vlm.extract()` / `local_vlm.polish()`，不经过 `assert_outbound_safe()`。

### 15.6 隐私边界

线上模式：

- 不外发：姓名、手机号、邮箱、身份证、住址；
- 单位名 / 学校名：默认替换为 `〔单位1〕`、`〔学校1〕` 占位符，导出时本地回填；
- 用户同意：逐次授权，页面明确写“仅发送去标识化后的简历正文，不发送姓名 / 手机号 / 邮箱”；
- 审计只记录：provider / model / 字段名 / 错误码 / 是否同意 / 实际模式，**不记正文、不记差集、不记真实单位名**。

本地模式：

- 全本地处理，不出网；
- 无需外发同意提示；
- 响应同样标记 `model_mode=local`。

### 15.7 新增任务清单

| 任务 | 作用 | 线上 | 本地 |
|---|---|---|---|
| `resume_extract_text` | PDF / DOCX 文本字段解析 | ✅ | ✅ |
| `resume_extract_image` | 图片简历识别 | 需 vision 支持 | ✅（本机视觉模型） |
| `resume_polish` | 表达润色 + 话术注入 | ✅ | ✅ |
| `resume_layout_plan` | 输出内容编排计划 | ✅ | ✅（宽松承接） |

任务入口统一在适配层，路由层只传 `model_mode`，不感知底层模型。

### 15.8 接口改动

- `/api/resume-polish` 和 `/api/resume-extract` 请求新增可选 `model_mode`: `api` / `local`；
- 响应新增：`model_mode`（实际使用的模式）、`fallback_reason`（如发生降级）、`llm_status`；
- 现有 `layout_plan` / `layout_status` / `phrases_used` / `polished` / `diagnostics` 全部保持不变；
- 服务端校验 `model_mode` 合法性，前端传值不信任；模式最终以服务端实际执行结果为准。

### 15.9 与字段补齐的关系

字段补齐（P0）与模式切换（P1）独立：

- 字段补齐负责“数据完整”：模板槽位缺失 → 用户补填，不允许模型编造；
- 模式切换负责“谁来生成”：API 或本地，只影响 JSON 产出质量；
- 无论哪种模式，都必须先过字段补齐闸门，再进模型链路。

### 15.10 分阶段落地

| 阶段 | 内容 | 验收 |
|---|---|---|
| **P0 字段补齐** | 模板槽位扫描、缺失/无效字段提示、导出前强校验、`...` 过滤 | 不再出现“专业技能 ...”，缺字段阻断导出 |
| **P1 适配层** | 新增 `resume_llm.py`、4 个任务注册、双模式共用闸门 | 两种模式产出契约一致，闸门行为一致 |
| **P2 前端切换** | 模式按钮、就绪状态、降级提示、逐次同意 | 用户可手动切换，无静默降级 |
| **P3 图片链路** | vision 探测、本地/线上分流 | 图片简历两种模式都能处理或明确提示 |

### 15.11 验收清单

1. 服务端未配置任何 API 时，选“用户 API”得到明确提示，不自作主张走任何服务端模型；
2. API 失败时不自动切本地，除非用户显式勾选；
3. 切换到本机后，同一份简历能完整走通解析 → 润色 → 编排 → 导出；
4. 两种模式下，事实闸门、话术闸门、DOCX 渲染行为一致；
5. 线上模式发出的请求里没有姓名 / 手机号 / 邮箱，单位名是占位符；
6. 本地模式响应标记 `model_mode=local`，且无任何外发；
7. 两份 `workbench.html` 保持字节同步；
8. 全套测试无新增 FAIL。

### 15.12 一句话

> **双模式不是两套链路，而是一套链路的两个“JSON 生产者”：线上用用户自己的 API 换效果，本地留作降级和离线兜底；模式由用户按钮决定，闸门和渲染共用不变。**
