#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""防止两份 workbench.html 手工同步漂移：内容必须逐字节一致。

服务端实际提供根目录 workbench.html；web/public/workbench.html 是 Next.js 构建副本。
历史多次靠人工 cp 同步导致改版只对一半生效，这里在回归套件里做硬校验。
"""
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
A = ROOT / "workbench.html"
B = ROOT / "web" / "public" / "workbench.html"

passed = 0
failed = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print("PASS " + label)
    else:
        failed += 1
        print("FAIL " + label + ("  -> " + detail if detail else ""))


def main() -> int:
    check("两份 workbench.html 都存在", A.exists() and B.exists())
    if A.exists() and B.exists():
        a = A.read_bytes()
        b = B.read_bytes()
        check("两份 workbench.html 内容一致（无手工同步漂移）", a == b,
              "root=%d bytes, public=%d bytes" % (len(a), len(b)))
        text = A.read_text(encoding="utf-8")
        check("长耗时调用有阶段性进度提示与冷启动说明",
              text.count("stageProgress(") >= 4 and "首次加载约 1 分钟" in text)
        check("面试逐题与报告有明确阶段状态",
              text.count("ivStage(") >= 5 and "正在生成面试报告" in text)
        check("润色请求带解析会话与手改覆盖字段",
              "payload.session_id=RP.parseSessionId" in text and
              "payload.session_overrides=" in text and "RP.parseFields=" in text)
        check("解析按钮内嵌进度条（读文件 → 模型识别 → 完成）",
              'id="inParseBar"' in text and "pdTick(88" in text and
              "pdSet(100,'识别完成')" in text and "function pdEnd()" in text)
        check("润色结果展示话术召回 / 采纳归因",
              "data.recalled_cards" in text and "data.applied_cards" in text and
              "表达范式：召回" in text)
        check("知识入库文件入口合并为点击/拖放三合一按钮",
              'id="kbPick"' in text and 'id="kbParse"' in text and
              'id="kbClear"' in text and "kbPicked" in text and
              "dragenter" in text and "kbParseFile(f)" in text)
        check("洞察证书/荣誉合并为单一字段且解析回填合并值",
              'id="insCerts"' in text and "证书 / 荣誉（逗号分隔）" in text and
              "insHonors" not in text and "autoSet('#insCerts',certHonors,'certs')" in text)
        check("辅导上下文快照与本地结构化意图接线",
              "const COACH_CTX=" in text and "coachCtxRefresh()" in text and
              "coachRouteIntent(msg,COACH_CTX)" in text and
              "app_context:COACH_CTX" in text and "project:project" in text)
        check("辅导按意图渲染官方入口 / 依据且本周动作按意图收敛",
              "d.data.docs" in text and "d.data.evidence" in text and
              "wantsPlan=(route.intent==='job'||route.intent==='general'" in text and
              "route.intent==='mixed'&&(route.topics||[]).includes('job')" in text and
              "const acts=wantsPlan?" in text and
              "intent:route.intent" in text and "'intent:msg.slice" not in text)
        check("辅导复合意图前后端分流一致",
              "if((docHit||jobHit||projHit)&&itvHit)" in text and
              "projHit?['project']:[]" in text and
              "intent='mixed'" in text and
              "topics:route.topics" in text and
              "route.topics.join('+')" in text)
        check("简历片段作为本人材料注入辅导专家并标注来源",
              "kind:'resume'" in text and "title:'我的简历片段'" in text and
              "含你的简历片段" in text and "resumeTxt" in text and "projTxt" in text)
        check("学习栈 / 面试报告摘要回流辅导上下文",
              "LR_STACKS=stacks.map" in text and "IV.report=" in text and
              "COACH_CTX.history.push" in text)
        check("定向学习增强接线完整（无来源分类标签）",
              "function renderLearning()" in text and "lp-progress-fill" in text and
              "function exportLearningMd()" in text and
              "function lrToggleKnown(name)" in text and
              "s.how" in text and "s.check" in text and
              "lp-basis" not in text and "BASIS_LABEL" not in text and
              "通用推测" not in text,
              "来源分类标签未清除")
        check("定向学习无模型时不兜底：失败即明确报错",
              "function lrLocalStacks" not in text and
              "function lrLinkFor" not in text and
              "const LR_OFFICIAL" not in text and
              "定向学习需要线上大模型" in text and
              "未配置时不提供本地兜底路径" in text,
              "假兜底未清除或失败提示缺失")
        check("补学清单只在洞察页作淡提示，不进入定向学习输入",
              "已提炼 '" in text and "仅用于模拟面试的反馈与复盘" in text and
              "生成学习方向时会自动参考" not in text and
              "补学清单（可留空）" not in text and
              "id=\"lrSource\"" not in text and
              "LR_AUTO" not in text and
              "补充想学的技能（选填）" in text,
              "补学清单仍在洞察页抢戏或定向学习重复展示")
        # 定向输入锚定：lrGen 只读当前输入框 + 现场检索，不读任何 INSIGHT 快照
        _lr = text.split("$('#lrGen').onclick=async()=>{", 1)[-1].split("/* ---- 03 模拟面试", 1)[0]
        check("定向学习输入锚定：不读洞察缓存的缺口/岗位/上下文/素材快照",
              "INSIGHT.gaps" not in _lr and "INSIGHT&&INSIGHT.role" not in _lr and
              "INSIGHT.career_context" not in _lr and "INSIGHT.materials" not in _lr and
              "INSIGHT&&INSIGHT.major" not in _lr and "INSIGHT&&INSIGHT.skills" not in _lr and
              "const gaps=($('#lrGaps').value||'')" in _lr and
              "career_context:expertContextFromInputs()" in _lr and
              "top_k:4});" in _lr,
              "lrGen 仍在读 INSIGHT 快照，同一简历会因重做洞察换内容")
        check("定向学习 gaps 留空即空，不静默回填补学清单",
              "manual.length?manual:((INSIGHT&&INSIGHT.gaps)" not in _lr and
              "gaps:gaps, role:goal.slice(0,80)" in _lr,
              "仍有补学清单静默回填")
        sys.path.insert(0, str(ROOT))
        import learning_links as _ll
        check("复合技术名认出主技术，泛化词不编 URL",
              _ll.link_for("Python 异步编程").startswith("https://docs.python.org/") and
              _ll.link_for("Spring Cloud 微服务").startswith("https://spring.io/") and
              _ll.link_for("机器学习") == "",
              "复合名匹配或空串契约被破坏")
        check("模拟面试出题与定向学习解耦",
              "定向学习不会改写模拟面试题目" in text and
              "学习路径只用于自己补学" in text and
              "function sendLearningToInterview()" not in text and
              "IV.focusStacks" not in text and
              "lr-to-iv" not in text and
              "gaps:IV.gaps.slice(0,8), top_k:4" not in text and
              "skills:(IV.focusStacks||[]).slice(0,8)" not in text)
        check("模拟面试每题按当前 stage/mode 重新检索",
              "const STAGE_Q" not in text and
              "stage:stageName.slice(0,60)" in text and
              "mode:mode, top_k:4" in text and
              "IV.materials=mapMats(ctx.materials)" in text and
              "第 '+(IV.stage+1)+' 题检索" in text,
              "每题检索未接线或仍用固定题本")
        check("模拟面试无兜底：检索/出题/反馈/报告失败即明确报错",
              "不出兜底题" in text and "不出兜底内容" in text and
              "function ivFail" in text and
              "catch(e){report=null}" not in text and
              "已记录。这句话还缺" not in text and
              "结构：每题按背景" not in text,
              "仍有静默兜底或固定内容")
        # 切页动画：go() 内部写 hash 走 pushState，不触发 hashchange，
        # 避免内部导航被 hashchange 处理器提前收遮罩 / 提前解锁 animating。
        check("切页动画内部导航用 pushState，不触发 hashchange",
              "if(location.hash.slice(1)!==id)history.pushState(null,'','#'+id)" in text and
              "if(location.hash.slice(1)!==id)location.hash=id" not in text and
              "window.addEventListener('hashchange'" in text,
              "go() 写 hash 又触发 hashchange，过场遮罩会被提前收起")
        node = shutil.which("node")
        if node:
            scripts = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", text, re.S))
            probe = ROOT / "tests" / "out" / "_wb_check.js"
            probe.parent.mkdir(parents=True, exist_ok=True)
            probe.write_text(scripts, encoding="utf-8")
            result = subprocess.run([node, "--check", str(probe)],
                                    capture_output=True, text=True)
            check("页面内联脚本语法通过", result.returncode == 0, result.stderr[:200])
    print("\n%d PASS / %d FAIL" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
