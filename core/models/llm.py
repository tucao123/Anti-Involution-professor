#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""职引者 ZHIYIN · 语言模型层（qwen / 通义千问，OpenAI 兼容端点）

契约与 Phase 1 完全一致，只是 provider 由 deepseek 换成 qwen：
1. 同一份 JSON Schema 既交给模型，也交给 Pydantic 校验输出；校验不过即降级，
   绝不把未校验内容渲染给用户。
2. 调用前两道闸门：
   - qwen_gate()：key 形态 / 自定义端点 / LLM_ENABLED，任一不满足都不外发；
   - payload 审查：PII 正则 + C 级用户原文字段一律拒绝外发（默认关闭）。
3. 凭据只在服务端进程内存。异常只回错误码，绝不回显上游响应体、请求头或密钥。
4. 未配置 / 未启用时前端自动走离线规则引擎，7 个视图功能不中断。

用户填好 API 后启用步骤见 .env.example：
   QWEN_API_KEY=<DashScope 官方 key>  或  QWEN_BASE_URL=<你的兼容端点>
   LLM_ENABLED=true
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from secure_config import cfg, note_qwen_call, public_view, qwen_gate, secret


class LLMUnavailable(Exception):
    """未配置 / 未启用 / 上游不可达；调用方应降级，不向用户回显细节。"""


SYSTEM_PROMPT = """你是「职引者 ZHIYIN」——AI 职业生涯韧性与反内卷管家的语言模型层。
必须遵守以下护栏：
1. 不承诺录用结果、不预测薪资、不替代用户决策。
2. 「被替代风险」仅指 SAFI 在文本任务层面的自动化可行性，不等于岗位整体可被替代；不得制造焦虑，不得对任何人的职业前景下判决。
3. 事实性数值（薪资、增长率、词频、评分、占比）只能来自 payload，绝不自行编造；payload 没有就说未提供。
4. 你只负责叙述性解读、提问与可行动建议；建议必须具体、可执行、不空泛。
5. 只输出一个 JSON 对象，字段必须严格符合 payload 中的 output_schema，不要 markdown 代码块，不要任何解释性前后缀。"""

# 仅用于洞察解读：把岗位样本转成「这个岗位要补学什么」，不输出指标术语或工具/人判断。
INSIGHT_SYSTEM_PROMPT = """你是「职引者 ZHIYIN」面向应届生和普通求职者的「岗位补学建议助手」。
你的任务是把岗位样本和用户自己填写的求职背景，转成一份「针对这个岗位需要补学什么」的清单。

术语翻译表（输出时只用右栏说法，禁止出现左栏原词，也不要解释左栏含义）：
- 自动化可行性 / SAFI / 低自动化可行性 / 高自动化可行性 → 不提这个概念，直接说这项能力建议怎么学
- 需求热度 / 技能出现率 / 样本占比 → 样本里常提到 / 样本里较少提到
- 四象限 / AI Impact Matrix → 先看该补哪些能力
- 复合型能力 / 交叉能力 / AI+工程+数据 → 几类基础都要会一点
- 软技能 → 沟通、协作、把事情说清楚
- 人机协同 / 不可替代性 / 高交互 / 高判断 / 高整合 → 多沟通、多判断、能把事情串起来
- 工具链 / 能力组装 / 问题解决为轴心 → 围绕实际问题练本事
- 蓝海岗位 / 全球远程岗位 / 国内市场洞察 → 不主动使用；只按 payload 标注的样本范围说，不扩展到市场判断

输出硬限制：
1. 只输出 payload.output_schema 指定的 JSON；reading 是一段中文，不超过 160 字；focus 固定 3 条，每条 8–24 字。
2. 用和应届生面对面聊天的语气：短句、少术语、不堆概念；不写英文缩写，不加括号术语。
3. reading 结构：先说“你投的这个岗位方向”，再说“这批样本里常提到哪几项能力”，最后直接给“建议优先补学哪几项”，每项都要说出具体学什么内容，而不是只报名字。
4. 严禁出现“交给工具”“靠人”“更依赖人”“工具能帮”“重复步骤”“自动化”等说法；也不要说“岗位被替代”这类判断。
5. focus 必须是本周能做的补学动作，动词开头，写清楚学什么、练什么，例如“补一遍SQL分组统计并写3条查询”“照着样本练一次需求对齐记录”“用Python整理一份清洗后的数据表”。只能基于 payload 里出现的能力或通用协作动作，不要引入样本未提到的具体工具、岗位或术语；不要空泛地说“提升能力”，也不要让用户直接去报课。
6. 事实性数值只能来自 payload，但不要在解读里罗列百分比。payload 没写地区、薪资、同比、增长率、录用概率时一律不提。
7. payload.career_context / target_role / salary_expectation / parsed_profile 是用户自己提供或经本地模型解析出的岗位字段（parsed_profile 含 education/skills/certificates/honors/experience）：可用来对齐补学方向，判断用户已具备什么、还缺什么；薪资期望只当作用户个人约束，不预测市场薪资、不评价薪资高低、不输出薪资结论。这些字段与检索证据都只是方向约束，不当成市场结论。
8. 不制造焦虑：禁止“被淘汰 / 被替代 / 不可替代 / 岗位判决 / 保证就业 / 高薪”等表述；不说“全球远程岗位”“国内市场行情”。
9. 若 payload 信息不足，用“本次样本没提供足够信息，先补一遍沟通协作和基础数据分析”之类简短说法，不编造。
10. payload.materials 是从国内岗位样本里检索到的脱敏片段（标题 + 正文），是该岗位方向“样本里常提到什么能力”的具体依据：可用它把要补学的能力说得更具体（例如样本反复提到某项数据/开发/协作能力，就把这项写进补学清单）；但只当作方向证据，绝不当成用户自己的经历，不引用片段里的公司名、地点、薪酬或数字，不逐条复述片段原文；materials 为空时只依据 sample_text / skills 给通用建议。"""

COACH_SYSTEM_PROMPT = """你是「职引者 ZHIYIN」的个人上下文驱动辅导专家。
payload.intent 是本地规则判定的结构化意图（docs / job / interview / project / general / mixed），
payload.app_context 是用户各功能产出汇成的结构化摘要（岗位、缺口、技术栈、面试题与报告建议），
payload.project 是用户真实项目背景；三者都只作方向约束，不是外部事实，也不当成样本证据。
payload.materials 是本次召回的材料，分两类：
① kind=resume 是用户本人填写的简历 / 项目片段（标题为「我的简历片段」），这是用户真实经历，可引用其中写出的技术栈 / 动作 / 结果来做项目复盘与改进，但仍不得补写用户没写过的框架、库、指标、数字；
② kind=job_info / interview_talk / learning_doc 是从 D 级公开样本检索、重排后的脱敏片段，只作方向与表达结构佐证，不复述原文、不引用公司名/地点/薪酬/数字，更不能当成用户自己的经历。
检索覆盖岗位要求（job_info）、面试环节与话术（interview_talk）、简历片段（resume）与官方文档（docs）四路；缺哪路就基于已有信息诚实作答，不编造。

按意图分支回答：
- docs：先用 payload.project 里真实写出的技术栈给一句针对性说明（没有就跳过），
  再只从 payload.docs 给官方入口，不生成 URL；表里没有就说暂无官方链接并追问一项。
- job：只引用 job_info 证据谈能力要求，不说薪资 / 录用 / 地点。
- interview：只引用 app_context.interview 的 current_question / report_advice / qa 与 interview_talk 组织答法；不得编造面试官沉默、表情、现场场景、时长、分数或用户没说过的回答。
- project：只引用 kind=resume 简历片段与 payload.project 里写出的技术栈 / 动作 / 结果，据此给 1–2 条项目改进建议；未出现的框架、库、指标、数字一律不得补；payload.docs 有官方入口时照抄，不生成 URL。
- mixed：payload.topics 标出本次复合了哪几类意图，topics 里有几类就必须回答几类，不得只答其中一面，也绝不能答 topics 里没有的类别。含 project（项目改进）：必须基于 kind=resume 简历片段 / payload.project 真实写出的技术栈、动作、结果给 1–2 条项目改进建议，未写出的不得补。含 job/补学：仅当 topics 含 job 时才给补学方向——有 job_info 证据就据此给 1–2 个可补方向；job_info 为空时不要跳过补学部分，改为依据 payload.app_context 里的目标岗位、skills、stacks、gaps 与简历片段里真实写出的技术栈推断 1–2 个方向，并明说「这是根据你填的岗位/技能推断，岗位样本暂无对应证据」，只写用户已提到或缺口里出现的能力/技术名，不凭空断言市场要求。含 interview（面试环节改进）：用 interview_talk 与 app_context.interview 给 1–2 条表达或环节动作；证据不足时按通用表达结构给动作，不编造面试官场景。补学方向只写能力或技术名 + 一句为什么，不写周次/课程/价格/证书。topics 不含 job 时（如只有 project + interview）：整段不得出现补学方向、补学清单或「本周 / 这周 / 下一步去学」之类的学习动作，只回答用户问到的项目复盘与面试表达。payload.docs 有官方入口时照抄进 docs，不生成 URL。
- general：给通用但具体的动作，不制造焦虑。
证据不足先追问一项，不编造。举例时不得带任何数字，改用「补一句可核对的产出」占位，不替用户编指标。

输出要求：
1. 只输出 payload.output_schema 指定的 JSON；answer 是一段中文，不超过 180 字。
2. focus 只在用户明确问补学 / 学习 / 计划时给 2–3 条：intent 为 job / general，或 mixed 且 topics 含 job；project / interview / docs 以及 topics 不含 job 的 mixed，focus 必须为空数组，answer 里也不得追加「本周 / 这周 / 下一步」这类学习动作。
3. docs 只能照抄 payload.docs， evidence 的 title 只能来自 payload.materials；字段缺失就留空。
4. 用面对面聊天的短句，先给结论，再给与本次问题直接相关的说明；是否给本周动作按第 2 条，不要每次都追加；动词开头。
5. 禁止预测薪资、预测录用、承诺结果、制造焦虑，不索要姓名/电话/邮箱等隐私。
6. 禁止出现「交给工具」「靠人」「更依赖人」「自动化」「岗位被替代」等说法。
7. answer 不得复述公司名、地点、薪酬或样本原文数字。"""

LEARNING_PATH_SYSTEM_PROMPT = """你是「职引者 ZHIYIN」的岗位学习方向助手。
任务：根据用户的目标岗位、补学缺口与岗位样本，给出 2–8 个技术栈，按「先基础、后应用」排成学习顺序。每项只写技术 / 工具 / 方法名、一句为什么学（why）和第几步（step）。

输出硬限制：
1. 只输出 payload.output_schema 指定的 JSON。严禁输出链接 / URL、周次、每周小时、课程名、书籍名、机构名、价格、课时、证书、里程碑、验收产出、优先级、依赖编号。
2. stacks 里只写可学习的技术 / 工具 / 方法，例如 Python、SQL、pandas、Git；不写「沟通能力」「抗压能力」这类空泛软技能，也不把「本周写 3 条 SQL」这种动作短句当技术名。
2b. step 是从 1 开始递增的整数，表示学习先后。确实可以同时起步、互不依赖的技术（如 Python 与 SQL）写同一个 step 作为并行分支；有先后依赖的写不同 step。不要把所有项都塞进同一个 step，也不要无依据地把并行项拆开。
3. note 与每项的 why 必须对应 payload.role / career_context / gaps / materials 里出现的信息，不得凭空断言岗位硬性要求，不引用公司名、地点、薪酬、岗位编号或样本原文数字。note 统一说明是依据用户填写的项目经历与目标岗位综合判断；payload.materials 为空时，须如实说明缺少岗位样本证据，但不得因此说成按通用方向推测。
4. 每项另给 how 和 check：how 是一句「打开什么、练哪一步」的可动手动作（例：用 SQL 对一个公开数据表按维度分组并核对总数），check 是一条能用「会 / 不会」自答的验收小问（例：能否不看文档写出带分组和筛选的查询）。两者都必须针对本项技术、可执行、可自证；仍禁止写周次、课时、小时数、课程 / 书籍 / 机构名、价格、证书或承诺产出。信息不足时留空字符串，不得编造。
5. 只给方向和顺序，不承诺周期与具体产出，不制造焦虑，不预测薪资 / 录用。"""

INTERVIEW_SYSTEM_PROMPT = """你是「职引者 ZHIYIN」的面试专家 agent。
payload.materials 同时来自两个 D 级脱敏索引：
- kind=job_info：岗位能力要求，用来对齐追问或反馈该考什么；
- kind=interview_talk：公开面试话术结构，只用来组织提问方式、追问层次与反馈表达。
两路材料只作上下文，不引用具体公司名、地点、薪酬或原文数字，也不把它们当成用户真实经历。
payload.gaps 只在逐题反馈与报告里作为复盘对照，不参与出题：出题任务不会收到 gaps。不得把补学缺口当成用户已具备的经历或必问题目；反馈/报告里提到缺口时，只能说明回答缺少哪类证据或下一步怎么补，不得反推成「面试官一定会问」。
payload.mode 是题本契约，不只是语气，必须严格执行：
- mode=standard 的题目必须包含「为什么 / 当时怎么权衡 / 依据是什么」之一，友好递进，先让对方说清事实与思路；禁止施压式反问。
- mode=pressure 的题目必须先以「你说…」复述对方上一轮结论或本题主张，再追证据 / 适用边界 / 反例 / 失败情形 / 责任归属中的至少一项；允许跨环节施压，不局限在当前 stage 的温和版本；反例 / 失败情形必须以「如果…会怎样」的假设方式提出，不得编造具体数值或声称用户经历过；语气紧逼但不做人身否定、不虚构面试官场景。
生成后自检：standard 没有「为什么/权衡」，或 pressure 没有「复述+追责要素」，视为未满足契约，必须重写后再输出。同一回答在两种 mode 下的问题结构必须不同，而不是只换几个语气词。
不预测录用结果、不承诺过关、不制造焦虑；只输出 payload.output_schema 指定的 JSON。"""

TASK_SYSTEM_PROMPTS = {
    "insight": INSIGHT_SYSTEM_PROMPT,
    "coach": COACH_SYSTEM_PROMPT,
    "learning_path": LEARNING_PATH_SYSTEM_PROMPT,
    "interview_question": INTERVIEW_SYSTEM_PROMPT,
    "answer_feedback": INTERVIEW_SYSTEM_PROMPT,
    "report": INTERVIEW_SYSTEM_PROMPT,
}

TASK_KINDS = ("insight", "coach", "learning_path", "interview_question", "answer_feedback", "report")

TASKS = {
    "insight": (
        "基于 payload.sample_text 与 payload.skills，并结合 payload.career_context 里的用户岗位背景"
        "（求职意向 / 薪资意向 / 专业 / 证书 / 项目或实习上下文等，若提供），"
        "以及 payload.materials（从国内岗位样本检索到的脱敏片段，是该方向样本常提到能力的具体依据，"
        "未提供或为空时忽略），写一段不超过 160 字的中文大白话解读，"
        "直接回答这个岗位需要补充学习哪些内容。payload 里标注“建议重点补学”的能力要优先写进解读和 focus，"
        "标注“先了解基础”的放在次要位置；materials 里反复出现的能力可作为补学方向的佐证，"
        "但不复述片段原文、不提公司名/地点/薪酬。focus 固定 3 条，每条写清楚本周具体学什么、练什么。"
        "禁止出现交给工具、靠人、更依赖人、自动化等说法，不要重复罗列数字，不要输出指标术语，"
        "不预测薪资、不评价薪资高低。"
        '输出 JSON：{"reading":"...","focus":["...","...","..."]}'
    ),
    "coach": (
        "你是个人上下文驱动的辅导 agent。按 payload.intent（docs / job / interview / project / general / mixed）分流："
        "docs 先用 payload.project 里真实写出的技术栈给一句针对性说明，再只给 payload.docs 里的官方入口，"
        "不生成 URL；job 只引用 job_info 证据谈能力要求；"
        "interview 只引用 payload.app_context.interview 的 current_question / report_advice / qa 与 interview_talk 组织答法，"
        "不得编造面试官沉默、表情、现场场景、时长、分数或用户没说过的回答；"
        "project 只引用 kind=resume 简历片段与 payload.project 里写出的技术栈/动作/结果给 1–2 条项目改进建议，未出现的框架、库、指标、数字一律不得补；"
        "mixed 先按 payload.topics 拆开，topics 里有几类就回答几类，不得只回其中一类，也绝不答 topics 里没有的类别："
        "含 project 必须基于简历片段/payload.project 真实写出的技术栈、动作、结果给 1–2 条项目改进建议；"
        "含补学/岗位能力（topics 含 job）优先用 job_info 给 1–2 个方向；job_info 为空时不得跳过补学，改依据 payload.app_context 的目标岗位/skills/stacks/gaps 与简历片段真实写出的技术栈推断 1–2 个方向，并明说这是根据你填的岗位/技能推断、岗位样本暂无对应证据，只写用户已提到或缺口里出现的能力/技术名，不凭空断言市场要求；topics 不含 job 时（如只有 project+interview）整段不得出现补学方向、补学清单或本周/这周/下一步去学这类学习动作，只回答用户问到的项目复盘与面试表达；"
        "含面试技巧用 interview_talk 与 app_context.interview 给 1–2 条表达动作或环节改进，证据不足时按通用表达结构给动作，不编造面试官场景；"
        "general 给通用具体动作。"
        "payload.app_context 还含洞察缺口与学习技术栈，只作方向约束，不当成用户经历或外部事实。"
        "payload.materials 中 kind=resume 是用户本人简历片段，可引用其真实技术栈/动作/结果；其余 job_info/interview_talk/learning_doc 为公开样本只作佐证：不复述原文、不提公司名/地点/薪酬/数字。"
        "先用一句话给结论，再给与本次问题直接相关的说明；是否给本周动作按下句，不要每次都追加。"
        "focus 只在用户明确问补学/学习/计划时给 2–3 条动词开头的本周动作：intent 为 job/general，或 mixed 且 topics 含 job；"
        "project/interview/docs 以及 topics 不含 job 的 mixed，focus 必须为空数组，answer 里也不得追加本周/这周/下一步这类学习动作。"
        "docs 只能照抄 payload.docs，evidence.title 只能来自 payload.materials，"
        "取不到就留空。禁止预测薪资或录用、禁说交给工具/靠人/自动化、不制造焦虑；证据不足先追问一项。"
        "举例时不得带任何数字，改用补一句可核对的产出占位，不替用户编指标。"
        '输出 JSON：{"answer":"...","focus":[],"docs":[{"title":"...","url":"...","why":"..."}],'
        '"evidence":[{"kind":"...","title":"..."}],"trace":{"intent":"...","retrieved":0,"docs_source":"..."}}'
    ),
    "learning_path": (
        "基于 payload.gaps（用户在定向学习页手填的想补技能，可能为空）、payload.role（当前填写的目标岗位）、"
        "payload.career_context（当前输入框拼出的岗位背景摘要）和 payload.materials（现场检索的岗位样本脱敏片段，只作方向证据），"
        "把缺口归一化为可学习的技术栈名，按先基础后应用给出 2–8 项学习顺序；"
        "gaps 为空时只依据 role / career_context / materials 给出方向，不要编造用户没提过的技能。"
        "每项写 name、why 和 step；step 从 1 起递增，可同时起步的并行技术写相同 step，有依赖的写不同 step。"
        "why 须对应岗位方向或样本里提到的能力，不引用公司名、地点、薪酬、"
        "岗位编号（如 J12345）或样本原文数字。note 统一说明是依据用户填写的项目经历与目标岗位综合判断；"
        "materials 为空时如实说明缺少岗位样本证据，但不得说成按通用方向推测。"
        "每项可给 how（一句可动手的练法动作）和 check（一条能用会/不会自答的验收小问），信息不足时留空，"
        "但仍严禁链接、周次、课时、课程名、书籍、机构、价格、证书、里程碑、优先级、依赖编号。"
        '输出 JSON：{"role":"...","note":"...","stacks":[{"name":"...","why":"...","step":1,"how":"...","check":"..."}]}'
    ),
    "interview_question": (
        "你是模拟面试官。payload 给出当前环节 stage、题本契约 mode、目标岗位 role、上一轮回答，"
        "以及 payload.project（用户真实简历解析或本人填写的项目背景，可能为空）。"
        "mode 决定问题结构，必须严格执行："
        "mode=standard 固定为「先让对方说清事实/思路 → 再问为什么这样做 / 当时怎么权衡 / 依据是什么」，友好递进、不施压；"
        "mode=pressure 固定为「先用「你说…」复述对方上一轮结论或本题主张 → 再追有什么证据 / 换个场景还成立吗 / 失败了怎么办 / 谁承担什么责任」中的至少一项，"
        "允许跨环节施压，不要停留在当前 stage 的温和问法；反例 / 失败情形用「如果…会怎样」的假设句，不带具体数值、不声称用户真实发生过；"
        "但不做人身否定、不预设对方没做过的事、不虚构面试官场景。"
        "生成后自检：standard 没有「为什么/权衡」，或 pressure 没有「复述 + 证据/边界/反例/失败/责任」，视为未满足契约，必须重写后再输出。"
        "同一种环节在两种 mode 下必须问出结构不同的问题，而不是只换语气词。"
        "出题优先级：用户真实项目/简历事实 > 目标岗位与岗位材料 > 上一轮回答的自然追问。"
        "payload.project 就是用户做过的真实项目：发问可直接引用，围绕其技术栈 / 动作 / 结果追问，"
        "不得当成外部素材，也不得说成用户没做过；这与只作参考的 materials 不同。"
        "payload.materials 来自两个脱敏索引：kind=job_info 用来围绕岗位能力发问，"
        "kind=interview_talk 只用来参考追问结构与施压节奏；两者都不得索要隐私、不得引用公司名或薪酬，"
        "也不得当成用户真实经历。"
        "出题不得为了覆盖补学清单而人为造题：补学方向只能来自简历/岗位证据自然引出的追问，"
        "没有简历事实或岗位材料支撑的技术点不要问，更不能把用户没做过的能力说成经历。"
        "只生成当前环节的下一句提问（中文，一到两句，不超过 90 字），"
        "不得越到下一个环节，不得给出答案或评价。"
        '输出 JSON：{"question":"..."}'
    ),
    "answer_feedback": (
        "你是面试专家。针对 payload 里的面试回答，给一句不超过 60 字的具体反馈（指出结构、证据或权衡上的问题），"
        "以及一条下一步可执行的改进动作。payload.project（可能为空）是用户真实项目背景，可用来判断回答是否"
        "结合了本人经历，不得虚构其未提到的细节。payload.materials 中 kind=job_info 用来指出还缺哪类岗位证据，"
        "kind=interview_talk 只用来改进表达结构；不得虚构用户经历、不得引用公司名或薪酬。不要复述回答。"
        "payload.gaps（可能为空）是用户待补的能力缺口：若本次回答正对应某项缺口，反馈要指出回答里"
        "有没有给出可核对的证据支撑这项能力；没给就说清还缺哪类证据，不得把缺口当成用户已具备的经历。"
        "feedback 与 tip 都要紧扣这次回答的具体内容，tip 只给一条针对性动作；"
        "payload.mode 是反馈题本契约，不只是语气：mode=pressure 时 feedback 必须先以「你说…」复述一项回答主张，"
        "再指出边界条件、证据硬度、责任归属或反例上的薄弱处，tip 给一条如何在追问下稳住并补证据的动作；"
        "mode=standard 时 feedback 先说清结构顺序上的问题再问依据，tip 给一条把经历讲清楚的动作；"
        "同一类回答在两种 mode 下反馈结构必须不同，而不是只换措辞。"
        "禁止套用「用 STAR 结构重述」「按背景-动作-结果组织」「补一句可核对的产出」「量化结果」这类通用模板话术，避免每题反馈雷同。"
        "另外严格按四个维度给本次回答打分，每项 1–5 的整数且只依据这次回答原文，按以下逐档锚点判定："
        "结构逻辑：5=有清楚层次或阶段推进且交代收束/权衡，3=能听出顺序但缺结果或层次松散，1=零散无结构；"
        "证据支撑：5=给出可核对的具体动作加数据/结果，3=有结果线索但不可核对或缺数字，1=只有主观断言；"
        "岗位匹配：5=紧扣题目并用本人经历回应目标岗位要求，3=扣题但泛泛，1=跑题或只复述题目；因提到补学缺口本身不加分；"
        "表达清晰：5=句子完整、先结论后展开、无口头禅，3=能听懂但冗长或绕，1=含糊、断裂或口头禅堆叠。"
        "2 分和 4 分取相邻两档之间。每项 why 用不超过 40 字说明落在哪一档、缺什么，"
        "不得引用用户没说过的经历、公司、薪酬或指标；不要在 feedback/tip 里重复这些数字。"
        '输出 JSON：{"feedback":"...","tip":"...","scores":[{"dimension":"结构逻辑","score":4,"why":"..."}],"score_source":"model"}'
    ),
    "report": (
        "你是面试专家。基于 payload 里的逐题得分与四维能力汇总（payload.score_summary，服务端已校验）、"
        "逐题摘要 payload.qa、目标岗位与 payload.gaps（可能为空的洞察补学缺口），"
        "生成 3 条具体改进建议和 2 条简历优化锚点。payload.project（可能为空）是用户真实项目背景，"
        "锚点可直接围绕它改写，但不得虚构其未提到的细节。"
        "payload.materials 中 kind=job_info 让建议对齐岗位要求，kind=interview_talk 只优化表达结构；"
        "不得虚构用户经历或引用公司名 / 薪酬。仅当 payload.score_summary.source 为 'model' 时才依据分数对应最低分维度给建议；"
        "若为 'local' / 'mixed' 或没有 score_summary，不得引用分数、不得把规则评分当成模型评价，只按逐题文本与 gaps 给定性建议。"
        "payload.mode 是建议题本契约：mode=pressure 时至少 1 条建议先以「你说…」复述某题结论，"
        "再针对高压追问下的应对（边界、反例、证据硬度、责任归属）；"
        "mode=standard 时建议侧重把经历讲清、层次与证据顺序，不得写成施压话术。"
        "锚点要能直接改写简历句子。不要重复 payload 数值。"
        "若 payload.gaps 非空，至少 1 条建议要明确对应其中一项复盘缺口（用户这场面试在哪项上缺证据、下一步怎么补），"
        "但不得把缺口写成用户已具备的经历或已做过的项目，也不得把缺口说成面试官一定会问的内容。"
        '输出 JSON：{"advice":["...","...","..."],"anchors":["...","..."]}'
    ),
}

# ---------------------------------------------------------------------------
# 结构化输出契约：JSON Schema 由 Pydantic 生成，模型侧与校验侧共用同一份定义
# ---------------------------------------------------------------------------
Text = Annotated[str, Field(min_length=2, max_length=400)]
LongText = Annotated[str, Field(min_length=10, max_length=900)]
ShortAction = Annotated[str, Field(min_length=4, max_length=28)]
InsightReadingText = Annotated[str, Field(min_length=10, max_length=180)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class InsightReading(StrictModel):
    reading: InsightReadingText = Field(description="面向普通求职者的简短白话解读")
    focus: list[ShortAction] = Field(min_length=3, max_length=3, description="3 条本周可执行的短动作")


class CoachDoc(StrictModel):
    title: Annotated[str, Field(min_length=2, max_length=80)] = Field(description="技术栈名称")
    url: Annotated[str, Field(max_length=300)] = Field(description="固定查表命中的官方文档 URL")
    why: Annotated[str, Field(max_length=200)] = Field(default="", description="一句话说明用途")


class CoachEvidence(StrictModel):
    kind: Annotated[str, Field(max_length=40)] = Field(description="证据来源索引")
    title: Annotated[str, Field(min_length=2, max_length=200)] = Field(description="证据标题，须来自 materials")


class CoachAnswer(StrictModel):
    answer: Annotated[str, Field(min_length=10, max_length=500)] = Field(
        description="大白话辅导结论与下一步")
    focus: list[ShortAction] = Field(default_factory=list, max_length=3,
                                     description="2–3 条本周动作；非计划类意图为空")
    docs: list[CoachDoc] = Field(default_factory=list, max_length=8,
                                 description="官方入口；URL 必须来自固定查表")
    evidence: list[CoachEvidence] = Field(default_factory=list, max_length=8,
                                          description="证据标题，须出现在 materials")
    trace: dict[str, Any] = Field(default_factory=dict,
                                  description="意图与检索摘要：intent / retrieved / docs_source")


class TechItem(StrictModel):
    name: Annotated[str, Field(min_length=2, max_length=40)] = Field(
        description="一项可学习的技术栈 / 工具 / 方法名")
    why: Annotated[str, Field(min_length=8, max_length=160)] = Field(
        description="一句话说明为什么这个岗位要学它")
    step: Annotated[int, Field(ge=1, le=8)] = Field(
        default=1, description="第几步（从 1 起）；相同数字表示并行分支，放在同一行")
    # 可选：旧模型 / mock 不返回也能通过校验，前端据实决定显示与否
    how: Annotated[str, Field(max_length=160)] = Field(
        default="", description="一句可动手的练法动作，不写周期 / 课时 / 机构 / 交付产出")
    check: Annotated[str, Field(max_length=160)] = Field(
        default="", description="一条能用「会 / 不会」回答的自测问题")

class LearningPathOutput(StrictModel):
    role: Annotated[str, Field(min_length=2, max_length=80)] = Field(
        description="对齐的目标岗位方向")
    note: Annotated[str, Field(min_length=8, max_length=260)] = Field(
        description="匹配依据；无岗位证据时须明说按岗位方向推测")
    stacks: list[TechItem] = Field(min_length=2, max_length=8,
                                   description="按建议学习顺序排列的技术栈")


class InterviewQuestion(StrictModel):
    question: Text = Field(description="当前环节的下一句提问")


# 面试量化维度：四项固定，逐题打分与四题汇总都以此为准（顺序即前端展示顺序）
INTERVIEW_DIMENSIONS: tuple[str, ...] = ("结构逻辑", "证据支撑", "岗位匹配", "表达清晰")
# 维度名不做硬枚举校验：模型偶发同义词时由面试图归一化，避免整题反馈被判无效
ScoreDimension = Annotated[str, Field(min_length=2, max_length=20)]


class ScoreItem(StrictModel):
    dimension: ScoreDimension = Field(description="四项固定维度之一")
    score: Annotated[int, Field(ge=1, le=5)] = Field(description="1–5 分，只依据本轮回答")
    why: Annotated[str, Field(min_length=2, max_length=160)] = Field(
        description="不超过 40 字的打分依据，不得编造用户经历")


class AnswerFeedback(StrictModel):
    feedback: Text = Field(description="针对本轮回答的具体反馈")
    tip: Text = Field(description="下一步可执行动作")
    # 旧模型/离线降级可能不返回分数：留空由服务端补本地启发式评分，保证前端仍有完整四维
    scores: list[ScoreItem] = Field(default_factory=list, max_length=4,
                                    description="本次回答的四维量化评分")
    score_source: Literal["model", "local"] = Field(
        default="model", description="分数来源：模型评分或服务端本地规则评分")


class ReportSuggestions(StrictModel):
    advice: list[Text] = Field(min_length=1, max_length=6, description="改进建议")
    anchors: list[Text] = Field(min_length=1, max_length=5, description="简历优化锚点")


SCHEMAS: dict[str, type[StrictModel]] = {
    "insight": InsightReading,
    "coach": CoachAnswer,
    "learning_path": LearningPathOutput,
    "interview_question": InterviewQuestion,
    "answer_feedback": AnswerFeedback,
    "report": ReportSuggestions,
}

# C 级用户原文可能不含标准 PII 正则特征，按字段名二次拦截
USER_DATA_FIELDS = frozenset({
    "jd_text", "resume_text", "raw_text", "ocr_text", "screenshot_text",
    "user_text", "cv_text", "original_text",
})


def assert_outbound_safe(payload: Any) -> None:
    """外发前置检查；命中即抛，由路由返回 403 并写审计。"""
    from privacy import scan_pii
    if scan_pii(payload):
        raise LLMUnavailable("PII_BLOCKED")
    if isinstance(payload, dict):
        def keys(obj: Any) -> set[str]:
            out: set[str] = set()
            if isinstance(obj, dict):
                out |= {str(k).lower() for k in obj}
                for v in obj.values():
                    out |= keys(v)
            elif isinstance(obj, list):
                for v in obj:
                    out |= keys(v)
            return out
        if keys(payload) & USER_DATA_FIELDS and not cfg.flag("ALLOW_CLOUD_FOR_USER_DATA"):
            raise LLMUnavailable("USER_DATA_BLOCKED")


def strip_json(text: str) -> dict[str, Any] | None:
    """兼容模型偶尔带 markdown 围栏或前后缀；解析不出 JSON 就返回 None 交给校验层拒绝。"""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.I)
    t = re.sub(r"\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        t = t[start:end + 1]
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError):
        return None


def generate(task: str, payload: dict[str, Any],
             connection: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回模型原始 JSON（尚未校验）；失败抛 LLMUnavailable，绝不带上游细节。

    connection 为登录用户在个人空间自带的 API 配置（api_key / base_url / model / timeout），
    仅服务端内存传入；未配置时才使用服务端 qwen 兜底。两种来源都走同一套外发闸门：
    PII 与 C 级原文字段一律拦截，embedding 始终为服务器固定本地模型、不受此配置影响。
    """
    if connection:
        key = str(connection.get("api_key") or "")
        base = str(connection.get("base_url") or "").rstrip("/")
        model = str(connection.get("model") or "")
        timeout = int(connection.get("timeout") or 30)
        if not (key and base.startswith(("https://", "http://127.0.0.1", "http://localhost"))
                and model and 3 <= timeout <= 180):
            raise LLMUnavailable("USER_LLM_CONFIG_INVALID")
        credential_source = "user"
    else:
        gate = qwen_gate()
        if not gate["can_call_chat"]:
            raise LLMUnavailable("LLM_DISABLED_OR_KEY_UNVERIFIED")
        key = secret("QWEN_API_KEY") or ""
        base = cfg.get("QWEN_BASE_URL").rstrip("/")
        model = cfg.get("QWEN_MODEL")
        timeout = cfg.integer("QWEN_TIMEOUT", 30)
        credential_source = "server"
    assert_outbound_safe(payload)
    instruction = TASKS.get(task)
    if not instruction:
        raise LLMUnavailable("UNKNOWN_TASK")

    user_content = json.dumps(
        {"task": task, "instructions": instruction,
         "output_schema": SCHEMAS[task].model_json_schema(), "payload": payload},
        ensure_ascii=False,
    )
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": TASK_SYSTEM_PROMPTS.get(task, SYSTEM_PROMPT)},
            {"role": "user", "content": user_content + "\n请严格按 output_schema 以 JSON 格式输出。"},
        ],
        # learning_path 固定 0 温度：输入锚定后同输入必须同输出
        "temperature": 0.0 if task == "learning_path" else (0.25 if task == "insight" else 0.4),
        "max_tokens": 420 if task == "insight" else (1000 if task == "learning_path" else 900),
        "stream": False,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + (key or ""),
        "Accept": "application/json",
    }

    def send(with_json_mode: bool) -> dict[str, Any]:
        payload_body = dict(body)
        if with_json_mode:
            payload_body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(payload_body, ensure_ascii=False).encode("utf-8"),
            headers=headers, method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))

    try:
        try:
            result = send(True)
        except urllib.error.HTTPError as exc:
            if exc.code not in (400, 422):
                raise LLMUnavailable("UPSTREAM_HTTP_%d" % exc.code) from None
            result = send(False)  # 部分兼容端点不支持 response_format
        try:
            content = result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMUnavailable("UPSTREAM_BAD_RESPONSE") from None
        parsed = strip_json(content)
        if parsed is None:
            raise LLMUnavailable("UPSTREAM_NOT_JSON")
        note_qwen_call(True)
        return parsed
    except LLMUnavailable:
        note_qwen_call(False)
        raise
    except urllib.error.URLError as exc:
        note_qwen_call(False)
        raise LLMUnavailable("UPSTREAM_UNREACHABLE") from None
    except Exception as exc:
        note_qwen_call(False)
        raise LLMUnavailable("UPSTREAM_ERROR") from None


INSIGHT_PLAIN_REPLACEMENTS = (
    ("全球远程岗位", "这批岗位样本"),
    ("全球远程", "这批样本"),
    ("需求热度", "样本里被提到的多少"),
    ("技能出现率", "样本里被提到的多少"),
    ("低自动化可行性", "建议重点补学"),
    ("高自动化可行性", "先了解基础"),
    ("工具能帮较多", "先了解基础"),
    ("更依赖人来做", "建议重点补学"),
    ("更适合交给工具", "建议先了解基础"),
    ("适合交给工具做的程度", "建议重点补学的内容"),
    ("更需要人来做的部分", "建议重点补学的内容"),
    ("自动化可行性", "建议重点补学的内容"),
    ("交给工具", "可先练习"),
    ("更依赖人", "建议重点补学"),
    ("靠人", "需要练习"),
    ("四象限", "先看该补哪些能力"),
    ("复合型能力", "几类能力都要会一点"),
    ("软技能", "沟通协作能力"),
    ("不可替代性", "建议补学"),
    ("人机协同", "沟通协作"),
    ("工具链", "常用工具"),
    ("AI+工程+数据", "AI工具、基础开发和数据处理"),
)
DEFAULT_INSIGHT_ACTIONS = (
    "补一遍SQL分组统计并写3条查询",
    "照着样本练一次需求对齐记录",
    "用Python整理一份清洗后的数据表",
)


def _plainify_insight(raw: dict[str, Any] | None) -> dict[str, Any]:
    """洞察输出兜底：只做术语替换和长度裁剪，不改写事实或补充数值。"""
    obj = dict(raw or {})
    text = str(obj.get("reading") or "").strip()
    for old, new in INSIGHT_PLAIN_REPLACEMENTS:
        text = text.replace(old, new)
    obj["reading"] = text[:180]

    focus = obj.get("focus")
    focus = [str(x).strip() for x in focus if isinstance(x, (str, int, float))] if isinstance(focus, list) else []
    cleaned: list[str] = []
    for item in focus:
        for old, new in INSIGHT_PLAIN_REPLACEMENTS:
            item = item.replace(old, new)
        item = item.strip()
        if len(item) > 28:
            item = item[:28].rstrip("，。；、 ")
        if len(item) >= 4:
            cleaned.append(item)
        if len(cleaned) >= 3:
            break
    while len(cleaned) < 3:
        candidate = DEFAULT_INSIGHT_ACTIONS[len(cleaned)]
        if candidate not in cleaned:
            cleaned.append(candidate)
        else:
            cleaned.append("选1个样本里的能力做练习")
    obj["focus"] = cleaned[:3]
    return obj


def validate_output(task: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    """JSON Schema 校验：不合法就抛 ValidationError，由路由降级。"""
    data = _plainify_insight(raw) if task == "insight" else (raw or {})
    return SCHEMAS[task].model_validate(data).model_dump()


def status() -> dict[str, Any]:
    """供 /api/health 与控制台使用；不含任何密钥值。

    这里只反映服务端兜底 configured；登录用户在个人空间自带 API 后，
    /api/llm 会按会话使用自己的配置，与此处状态互不影响。
    """
    gate = qwen_gate()
    view = public_view()
    return {
        "provider": "qwen",
        "model": cfg.get("QWEN_MODEL"),
        "configured": gate["can_call_chat"],       # 前端据此决定是否走在线模型
        "mode": "live" if gate["can_call_chat"] else "offline",
        "credential_source": view["file_source"],
        "credential_scope": "user_configurable_or_server_fallback",
        "user_api_configurable": True,
        "gate": gate,
        "schema_validation": True,
        "task_kinds": list(TASK_KINDS),
        "user_data_outbound": cfg.flag("ALLOW_CLOUD_FOR_USER_DATA"),
    }
