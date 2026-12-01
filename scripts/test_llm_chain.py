# -*- coding: utf-8 -*-
"""
xhs-heat · test_llm_chain.py
验证 LLM 调用链的降级行为（与 portfolio 同规则）

三档：Agnes → Gemini → SenseNova
  - 首选异常/永久错误 → 自动换下一档
  - 429 → 该档冷却，本次调用继续往后走
  - 连续 3 次瞬时失败 → 本轮跳过该档（不再每次等超时）
  - 全部不可用 → 抛 Degraded（调用方降级为规则口径）

测试 2–5 用假后端（monkeypatch `_call_one`），不依赖网络，结果确定；
测试 1 是真实调用（验证链路本身通）。

用法：python scripts/test_llm_chain.py
"""

import copy
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import load_config, load_secrets  # noqa: E402
from llm_chain import Degraded, LLMChain, _RateLimited  # noqa: E402

FAIL = []


def chk(name, ok, detail=""):
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name, ("  → " + detail) if detail else ""))
    if not ok:
        FAIL.append(name)


def _cfg_all_keys(cfg):
    """把三档都造出 key，排除「本机没配 Gemini」这类环境干扰"""
    c = copy.deepcopy(cfg)
    for m in c["llm"]["chains"]["extract"]["models"]:
        m["api_key_env"] = "PATH"          # 用必然存在的环境变量占位
    return c


def main():
    load_secrets()
    cfg = load_config()
    names = [m["name"] for m in cfg["llm"]["chains"]["extract"]["models"]]
    print("链顺序:", " → ".join(names))

    # 1 真实调用：命中首个可用档
    ch = LLMChain(cfg, "extract")
    try:
        txt, used = ch.chat("只回答一个词。", "回复：OK", max_tokens=16)
        chk("真实调用命中首个可用档", used in names, "%s · %r" % (used, (txt or "")[:8]))
    except Degraded as e:
        msg = str(e)
        if "429" in msg:
            print("[SKIP] 真实调用：当前全档限流（429），跳过（链路逻辑由 2–5 项覆盖）")
        else:
            chk("真实调用命中首个可用档", False, "全失败：%s" % msg[:50])

    # 2 链首异常 → 落到第二档（假后端）
    ch2 = LLMChain(_cfg_all_keys(cfg), "extract")
    calls = []

    def fake_fail_first(b, system, user, max_tokens):
        calls.append(b["name"])
        if b["name"] == names[0]:
            raise RuntimeError("模拟超时")
        return "OK"

    ch2._call_one = fake_fail_first
    txt, used = ch2.chat("x", "y", max_tokens=8)
    chk("链首异常 → 降级到下一档", used == names[1], "调用序列 %s" % calls)
    chk("失败档记了 fail_streak", ch2.backends[0]["fail_streak"] == 1)

    # 3 429 → 该档冷却，本次继续往后
    ch3 = LLMChain(_cfg_all_keys(cfg), "extract")
    seq = []

    def fake_429_first(b, system, user, max_tokens):
        seq.append(b["name"])
        if b["name"] == names[0]:
            raise _RateLimited("模拟 429")
        return "OK"

    ch3._call_one = fake_429_first
    txt, used = ch3.chat("x", "y", max_tokens=8)
    chk("429 → 换下一档", used == names[1], "调用序列 %s" % seq)
    chk("429 档进入冷却（非永久拉黑）",
        ch3.backends[0]["blocked"] is False and ch3.backends[0]["cool_until"] > 0)

    # 4 连续 3 次瞬时失败 → 本轮跳过
    ch4 = LLMChain(_cfg_all_keys(cfg), "extract")

    def fake_always_fail_first(b, system, user, max_tokens):
        if b["name"] == names[0]:
            raise RuntimeError("模拟 503")
        return "OK"

    ch4._call_one = fake_always_fail_first
    for _ in range(3):
        ch4.chat("x", "y", max_tokens=8)
    chk("连败 3 次 → 本轮跳过该档", ch4.backends[0]["cool_until"] > 0,
        (ch4.backends[0]["blocked_reason"] or "")[:30])

    # 5 全档不可用 → Degraded
    ch5 = LLMChain(_cfg_all_keys(cfg), "extract")

    def fake_all_fail(b, system, user, max_tokens):
        raise RuntimeError("模拟全挂")

    ch5._call_one = fake_all_fail
    try:
        ch5.chat("x", "y", max_tokens=8)
        chk("全档失败抛 Degraded", False, "竟然成功了")
    except Degraded:
        chk("全档失败抛 Degraded", True)

    print("-" * 60)
    print("LLM 链测试：8 项，失败 %d 项" % len(FAIL))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
