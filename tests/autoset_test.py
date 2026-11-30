"""验证前端 autoSet 回填契约：空值清除旧自动回填、用户手改值保护。

原 bug：后端正确把原文没有的政治面貌 / 年龄锚定为空串，但 autoSet 遇到空值直接返回，
上次解析幻觉填入的「中共预备党员」「22岁」一直残留在输入框。
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def ok(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + ((" " + detail) if detail else ""))
    if not condition:
        global FAILED
        FAILED = True


FAILED = False


def auto_set_source() -> str:
    html = (ROOT / "workbench.html").read_text(encoding="utf-8")
    match = re.search(r"^function autoSet\(sel,val,key\)\{.*?^\}", html, re.S | re.M)
    assert match, "未找到 autoSet 函数"
    return match.group(0)


def run_node(script: str) -> str:
    process = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    if process.returncode != 0:
        raise AssertionError(process.stderr)
    return process.stdout.strip()


def main() -> None:
    # 两份页面必须一致（复用相同函数体，避免只改了一处）
    html2 = (ROOT / "web/public/workbench.html").read_text(encoding="utf-8")
    ok("两份页面 autoSet 一致", auto_set_source() in html2)

    source = auto_set_source()
    harness = """
const AUTO={};
const FIELDS={rpPolitics:{value:''},rpAge:{value:''}};
const $=sel=>FIELDS[sel.slice(1)]||null;
%s
const results=[];
results.push(autoSet('#rpPolitics','中共预备党员','rpPolitics'));  // 首次自动回填
results.push(autoSet('#rpPolitics','','rpPolitics'));              // 重导入：原文没有
results.push(FIELDS.rpPolitics.value==='');                        // 应清空
FIELDS.rpPolitics.value='群众';                                   // 用户手改
results.push(autoSet('#rpPolitics','','rpPolitics'));              // 空值不应覆盖手改
results.push(FIELDS.rpPolitics.value==='群众');
results.push(autoSet('#rpPolitics','共青团员','rpPolitics'));      // 手改非空也不覆盖
results.push(FIELDS.rpPolitics.value==='群众');
results.push(autoSet('#rpAge','22岁','rpAge'));                    // 年龄同样走 autoSet
results.push(autoSet('#rpAge','','rpAge'));                        // 重导入：原文没有年龄
results.push(FIELDS.rpAge.value==='');                             // 应清空
FIELDS.rpAge.value='24岁';                                        // 用户手改
results.push(autoSet('#rpAge','','rpAge'));                        // 空值不应覆盖手改
results.push(FIELDS.rpAge.value==='24岁');
console.log(results.map(Boolean).join(','));
""" % source
    result = run_node(harness)
    ok("空值清除旧自动回填 + 手改值保护",
       result == "true,true,true,false,true,false,true,true,true,true,false,true", result)
    print("=== autoset_test: %s ===" % ("FAIL" if FAILED else "PASS"))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
