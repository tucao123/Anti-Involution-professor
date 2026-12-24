# -*- coding: utf-8 -*-
"""Phase 3 单元回归：A1 辅导 / A2 语音口径 / A3 来源闸门 / A4 RRF / 配置与前端静态。

不依赖 HTTP 服务；外部依赖缺失时必须降级而不是报错。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import approval_gate
import coach
import embedding
import github_meta
import hybrid
import llm
import secure_config as sc
import sources

PASS = FAIL = 0


def check(cond, label, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS", label)
    else:
        FAIL += 1
        print("  FAIL", label, extra)


print("=== 1. 配置与 qwen 放行 ===")
gate = sc.qwen_gate()
check(gate["key_present"] and gate["endpoint_trustworthy"], "qwen 端点可信（不再被 key 形态误判）")
check("形态不符" not in gate["reason"], "放行理由不含过时的形态否决口径")
check(gate["can_call_chat"] == sc.cfg.flag("LLM_ENABLED"), "chat 仍受 LLM_ENABLED 闸门控制")
check(llm.status()["provider"] == "qwen", "provider 仍为 qwen")
q18 = approval_gate.gate("Q18")
check(q18["enabled"] and sc.cfg.flag("QDRANT_ALLOW_WRITE"),
      "Q18 需回执 + 配置双闸门同时满足才开启云写入")
check(q18["legal_review"] == "pending", "工程开关不等于法务书面结论")
check(not sc.cfg.flag("ALLOW_CLOUD_FOR_USER_DATA"), "C 级用户数据仍禁止出本机")

print("=== 2. A1 本地多轮辅导 ===")
check(coach.status()["cloud_called"] is False, "辅导状态声明从未调用云端模型")
r1 = coach.chat(None, "我想看看 Python 和 RAG 的技能差距", True)
check(r1["ok"] and r1["turn"] == 1, "首轮建立会话")
check("Python" in r1["slots"], "技能槽位已抽取")
r2 = coach.chat(r1["session_id"], "那下一步怎么练？", True)
check(r2["turn"] == 2 and r2["context_kept"], "多轮上下文由槽位维持")
check("Python" in r2["reply"], "第二轮仍引用第一轮技能")
g = coach.chat(r1["session_id"], "帮我预测一下月薪多少", True)
check(g["guardrail"] is True and "不能预测薪资" in g["reply"], "薪资护栏生效")
g2 = coach.chat(r1["session_id"], "能保证我一定进大厂吗", True)
check(g2["guardrail"] is True and "承诺录用概率" in g2["reply"], "录用承诺护栏生效")
p = coach.chat(r1["session_id"], "我的手机号 13800138000，邮箱 a@b.com", True)
check(p["pii_redacted"] >= 2, "PII 前置脱敏")
check(p["raw_text_persisted"] is False and p["raw_text_sent_to_cloud"] is False
      and p["cloud_called"] is False, "原文零落盘 / 零外发 / 零云调用")
check(coach.delete(r1["session_id"]) is True, "会话可撤回删除")
check(r1["session_id"] not in coach._debug_session_ids(), "删除后内存无残留")
try:
    coach.chat(None, "你好", False)
    check(False, "未授权必须拒绝")
except coach.ConsentRequired:
    check(True, "未授权必须拒绝")

print("=== 3. A4 RRF 混合检索 ===")
acc = {}
hybrid._rrf([{"source_id": "jobicy", "title": "T1", "text": "RAG 向量检索",
              "score": 0.8, "grade": "D", "chunk_id": "c1"}], "sparse", acc)
hybrid._rrf([{"source_id": "jobicy", "title": "T1", "text": "RAG 向量检索",
              "score": 0.7, "grade": "D"}], "dense", acc)
row = list(acc.values())[0]
check(len(acc) == 1, "跨通道归一去重")
check(row["channels"] == ["sparse", "dense"], "命中记录双通道")
check(abs(row["rrf_score"] - 2.0 / (hybrid.RRF_K + 1)) < 1e-9, "RRF 分数正确")
st = hybrid.status()
check("C 级" in st["user_data_policy"] and "稠密路" in st["user_data_policy"], "C 级只走本地稀疏路")
res = hybrid.search("向量检索 RAG", 5, use_dense=False)
check(res["ok"] and "comparison" in res, "稠密路关闭时仍返回可用结果")
check(res["backends"]["dense"] == "disabled", "稠密路关闭如实标注")
check(res["comparison"]["rrf_k"] == 60, "RRF k=60")
check(res["disclaimer"] and res["scope"]["representative_of_cn"] is False, "口径未外推国内市场")
cmp = hybrid.compare("RAG 向量检索", 3)
check(cmp["ok"] and "metrics" in cmp and "sparse_only" in cmp, "三路对比可核查")

print("=== 4. A3 公开仓库只读闸门 ===")
gs = github_meta.status()
check(gs["registered"] and gs["grade"] == "D", "来源已登记且为 D 级")
check(gs["anonymously_only"] and gs["used_today"] >= 0, "匿名只读限速可观测")
check("github_public_repos" in sources.SOURCES, "注册表含新来源")
check(any("Q21" in q for q in sources.LEGAL_QUESTIONS), "法务 Q21 已同步")
try:
    github_meta.fetch("../evil", "repo")
    check(False, "非法仓库路径必须拒绝")
except github_meta.GithubBlocked:
    check(True, "非法仓库路径必须拒绝")
old = sources.SOURCES["github_public_repos"]["legal_status"]
try:
    sources.SOURCES["github_public_repos"]["legal_status"] = "pending_legal"
    try:
        github_meta.fetch("langchain-ai", "langgraph")
        check(False, "fail-closed 拒绝未批准来源")
    except github_meta.GithubBlocked:
        check(True, "fail-closed 拒绝未批准来源（不发请求）")
finally:
    sources.SOURCES["github_public_repos"]["legal_status"] = old

print("=== 5. Embedding 与前端静态 ===")
es = embedding.status()
check(isinstance(es["bge_package_installed"], bool), "BGE 依赖状态可观测")
check(isinstance(es["bge_available"], bool) and bool(es.get("bge_reason")),
      "BGE 可用性与降级理由如实可观测（缺权重 / 缺依赖时不冒充语义向量）")
print("  INFO BGE: package=%s autoload=%s loaded=%s backend=%s" %
      (es["bge_package_installed"], es["bge_autoload"], es["bge_available"],
       es["selected_backend"]["user"]))
uv = embedding.embed(["用户自带的岗位描述片段"], scope="user")
check(uv["cloud_used"] is False, "用户侧向量未外发云端")
html = (ROOT / "workbench.html").read_text(encoding="utf-8", errors="ignore")
for token in ('id="insResult"', 'id="coachLog"', 'id="ivResult"', 'id="lrResult"',
              'id="topoCanvas"', 'id="inParse"', 'api/coach/chat', 'api/hybrid/search'):
    check(token in html, "前端含 %s" % token)
srv = (ROOT / "server.py").read_text(encoding="utf-8", errors="ignore")
check('"/api/resume/parse"' in srv and "UploadFile" in srv,
      "B1 文件上传端点按回执开放（仅 pdf / docx、内存解析、不落盘）")
check("RESUME_UPLOAD_MAX_BODY" in srv, "上传端点有独立体积上限")
check("job_info" in srv or "job_info" in (ROOT / "core" / "resume" / "resume_parse.py").read_text(encoding="utf-8"),
      "文件解析只走岗位信息抽取")
check("data-view" in html and "logoFloat" in html, "每视图动态拓扑主题 + 保留等距 logo")
check("不预测薪资" in html and "不承诺录用" in html, "边界声明如实保留在功能页面")

print("=== 6. 专家 agent RAG 接线（岗位专家 / 面试专家双索引） ===")
import hybrid as HB
hst = HB.status()
check("job_expert" in hst["expert_agents"] and "interview_expert" in hst["expert_agents"],
      "混合检索声明两类专家 agent")
check(set(hst["material_kinds"]) == {"job_info", "interview_talk", "learning_doc"},
      "三个逻辑索引 material_kind 已注册")
check("coach" in llm.TASK_KINDS and "coach" in llm.SCHEMAS,
      "岗位专家 coach 任务与输出契约已注册")
check("interview_question" in llm.TASK_SYSTEM_PROMPTS and
      "interview_talk" in llm.TASK_SYSTEM_PROMPTS["interview_question"],
      "面试专家提示词区分岗位 / 话术两路材料")
# 两个入口返回结构（无网络：字段为空时走 empty context，不抛异常）
_empty = {}
cjob = HB.for_expert(_empty, scene="coach")
check(cjob.get("ok") and cjob.get("trace", {}).get("scene") == "coach" and cjob.get("count") == 0,
      "岗位专家入口空字段返回空证据、不编造")
civ = HB.for_interview(_empty)
check(civ.get("ok") and civ.get("agent") == "interview_expert" and
      "job_materials" in civ and "talk_materials" in civ,
      "面试专家入口返回岗位 + 话术双路结构")
_talk = civ.get("talk_materials") or []
check(len(_talk) > 0 and all(m.get("kind") == "interview_talk" for m in _talk) and
      civ.get("trace", {}).get("talk_source") in ("builtin_generic", "index"),
      "话术路始终非空（索引命中或内置兜底）且标明来源")

# 压力面 / 标准面是题本契约，不只是语气参数
_sys_prompt = llm.INTERVIEW_SYSTEM_PROMPT
_q_prompt = llm.TASKS["interview_question"]
_fb_prompt = llm.TASKS["answer_feedback"]
_rp_prompt = llm.TASKS["report"]
check("mode=standard" in _sys_prompt and "mode=pressure" in _sys_prompt and
      "题本契约" in _sys_prompt and "为什么" in _sys_prompt and "复述" in _sys_prompt,
      "面试 system 提示词把 mode 定义为题本契约（复述 / 为什么）")
check("mode=standard" in _q_prompt and "mode=pressure" in _q_prompt and
      "问题结构" in _q_prompt and "生成后自检" in _q_prompt and
      "跨环节施压" in _q_prompt,
      "出题提示词锁死两种结构并允许压力面跨环节施压")
check("反馈题本契约" in _fb_prompt and "复述" in _fb_prompt and
      "边界条件" in _fb_prompt,
      "反馈提示词按契约区分（施压先复述再追边界证据）")
check("建议题本契约" in _rp_prompt and "复述" in _rp_prompt and
      "高压追问" in _rp_prompt,
      "报告建议按契约区分侧重")
# TASK_SYSTEM_PROMPTS 的三个面试任务都指向同一份含模式定义的 system prompt
check(all("mode=pressure" in llm.TASK_SYSTEM_PROMPTS[t]
          for t in ("interview_question", "answer_feedback", "report")),
      "三个面试任务的 system prompt 均含模式规则")
# payload 三个任务都要带 mode，链路才完整
_ig = Path(ROOT / "agents" / "interview_graph.py").read_text(encoding="utf-8", errors="ignore")
check(_ig.count('"mode": state.get("mode") or "standard"') >= 3,
      "出题 / 反馈 / 报告 payload 均携带 mode")

# 话术召回按环节 + 模式双重区分
_payload = {"target_role": "后端开发", "major": "计算机",
            "skills": ["Java"], "experience": "图书管理系统"}
_first = {}
for _stage in ("自我介绍", "项目追问", "压力面", "反问"):
    _q = HB._intent_queries(_payload, focus="后端开发", stage=_stage,
                            hint="面试 常见问法 应答结构 追问")[0]
    _first[_stage] = _q
check(len(set(_first.values())) == 4,
      "四个环节的话术查询串互不相同（环节词主导）")
check(all("压力面" not in q for s, q in _first.items() if s != "压力面"),
      "通用查询词不再含「压力面」污染所有环节")
check("施压" in _first["压力面"] and "压力面试" in _first["压力面"],
      "压力面查询含施压类专属词")
check("想问" in _first["反问"] and "收尾" in _first["反问"],
      "反问查询含收尾类专属词")
check("自我介绍" in _first["自我介绍"],
      "自我介绍查询含开场类专属词")
_qs = {}
for _mode in ("standard", "pressure"):
    _qs[_mode] = HB._intent_queries(_payload, focus="后端开发", stage="压力面",
                                    hint="面试 常见问法 应答结构 追问",
                                    mode=_mode)[0]
check(_qs["standard"] != _qs["pressure"] and "权衡" in _qs["standard"] and
      "责任" in _qs["pressure"],
      "同环节下 mode 切换会改变话术查询词")
# 检索入口把 query 记录进 trace：确认差异化查询真的传到了检索层
_rq = HB.for_interview(_payload, top_k=4, focus="后端开发", stage="压力面",
                       mode="pressure", strict_talk=True)
_tq = (_rq.get("trace", {}).get("indexes", {}).get("talk", {}).get("queries") or [])
check(any("施压" in str(q) for q in _tq),
      "压力面专属查询确实进入话术检索层：%s" % _tq)
# 出题严格路：强制话术检索为空，确认不使用内置通用话术冒充证据
_orig_retrieve = HB._retrieve
def _empty_talk_retrieve(payload, top_k, scene, kind, weights, rerank_note, **kw):
    if kind == HB.TALK_KIND:
        return {"ok": True, "materials": [], "trace": {"queries": [], "scene": scene,
                                                       "retrieval": "forced empty"}}
    return _orig_retrieve(payload, top_k, scene, kind, weights, rerank_note, **kw)
HB._retrieve = _empty_talk_retrieve
try:
    _rq_empty = HB.for_interview(_payload, stage="压力面", mode="pressure", strict_talk=True)
finally:
    HB._retrieve = _orig_retrieve
check(_rq_empty.get("ok") and not _rq_empty.get("talk_materials") and
      _rq_empty.get("trace", {}).get("talk_source") == "none",
      "严格路检索不到话术时留空且不启用内置兜底")
# 服务端与前端接线标记（架构拆分后路由在 routers/，LLMRequest 在 routers/common.py）
routers_src = "\n".join(
    p.read_text(encoding="utf-8", errors="ignore")
    for p in (ROOT / "routers").glob("*.py"))
common_src = (ROOT / "routers" / "common.py").read_text(encoding="utf-8", errors="ignore")
check('mode: Literal["standard", "pressure"]' in common_src,
      "专家 context 请求接受面试 mode 字段")
check('"/api/expert/context"' in srv + routers_src, "服务端注册统一专家 context 端点")
check("coach" in common_src.split("class LLMRequest", 1)[1].split("class", 1)[0],
      "LLM 请求白名单接受 coach 任务")
wb = (ROOT / "workbench.html").read_text(encoding="utf-8", errors="ignore")
mirror = (ROOT / "web" / "public" / "workbench.html").read_text(encoding="utf-8", errors="ignore")
for token in ("agent:'coach'", "agent:'interview'", "job_materials", "talk_materials", "task:'coach'"):
    check(token in wb, "功能页面前端含 %s" % token)
check(wb == mirror, "两份前端完全一致（含专家 RAG 接线）")

# 定向学习输入锚定：0 温度 + gaps 口径为用户手填（不再声称来自洞察缺口）
_llm_src = (ROOT / "core" / "models" / "llm.py").read_text(encoding="utf-8", errors="ignore")
_models_src = (ROOT / "agents" / "models.py").read_text(encoding="utf-8", errors="ignore")
check('0.0 if task == "learning_path"' in _llm_src and
      '0.0 if task == "learning_path"' in _models_src,
      "learning_path 两条生成路径均用 0 温度（同输入同输出）")
check("用户在定向学习页手填的想补技能" in _llm_src and
      "洞察对齐给出的补学缺口短句" not in _llm_src,
      "学习任务提示词口径改为当前输入，不再声称来自洞察缺口")

print("\n=== Phase 3 单元回归：PASS %d  FAIL %d ===" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
