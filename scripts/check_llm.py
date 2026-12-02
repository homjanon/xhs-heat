# -*- coding: utf-8 -*-
"""
xhs-heat · check_llm.py
逐个实测 LLM 链上每一档（绕过降级顺序，谁配了测谁）

用途：
  - 上线前确认三个 Key 都能用（本地 .env.local 或 CI Secrets）
  - 某个模型突然不可用时，判断是 Key 问题、额度问题还是模型下线

用法：
  python scripts/check_llm.py                # 测全部
  python scripts/check_llm.py --only Gemini  # 只测名字含 Gemini 的
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import load_config, load_secrets, log  # noqa: E402
from llm_chain import LLMChain  # noqa: E402


def main():
    load_secrets()
    cfg = load_config()
    only = ""
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        only = (sys.argv[i + 1] if len(sys.argv) > i + 1 else "").lower()

    chain = LLMChain(cfg, "extract")
    if not chain.backends:
        log("❌ 配置里没有模型")
        return 1

    log("模型链（配置顺序）:")
    for b in chain.backends:
        log("  %-24s %-42s %s" % (b["name"], (b["model"] or "")[:42],
                                  "Key 已配置" if not b["blocked"] else b["blocked_reason"]))

    log("")
    log("逐个实测（短请求，max_tokens=24）:")
    ok = fail = skip = 0
    for b in chain.backends:
        name = b["name"]
        if only and only not in name.lower():
            continue
        if b["blocked"]:
            log("  ⛔ %-24s 跳过（%s）" % (name, b["blocked_reason"]))
            skip += 1
            continue
        t0 = time.time()
        try:
            text = chain._call_one(b, "只回答两个字母。", "回复：OK", 24)
            dt = time.time() - t0
            body = " ".join((text or "").split())[:40]
            if not body:
                log("  ⚠️ %-24s %.1fs 返回空（HTTP 200 但无 content）" % (name, dt))
                fail += 1
            else:
                log("  ✅ %-24s %.1fs 返回「%s」" % (name, dt, body))
                ok += 1
        except Exception as e:
            dt = time.time() - t0
            log("  ❌ %-24s %.1fs %s: %s" % (name, dt, type(e).__name__, str(e)[:110]))
            fail += 1

    log("")
    log("小计：可用 %d / 失败 %d / 未配置 %d" % (ok, fail, skip))
    return 0 if fail == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
