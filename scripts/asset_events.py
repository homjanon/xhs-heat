# -*- coding: utf-8 -*-
"""
xhs-heat · asset_events.py
资产事件库（替代依赖小红书的旧规则）

旧链路的问题：events 只由 heat.update_events() 写，而它只在小红书主流程调用，
reference-only 路径从不调用 → events 永远空（2026-12-01 定位）。

新规则（数据全部来自现有车道）：
  1. news_surge       消息面突增：机构数 ≥8 且 条数环比 ≥ +50%（无基线时用 条数≥15）
  2. weibo_surge      讨论骤增：条数 ≥8 且 ≥ 近 7 日均值的 2 倍
  3. important_cluster 重要快讯：24h 内财联社标红（重要标记）≥2 条。   ⚠️ 「标红」= 财联社编辑给重要电报做的标记，只代表重要程度，不是风险预警

事件标题 = 规则给事实 + LLM 补一句人话（LLM 失败则只用规则文本）。
"""

import os
import sys
from datetime import date as _date
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import DATA_DIR, log, now_cn, read_json, write_json  # noqa: E402

EVENTS_PATH = os.path.join(DATA_DIR, "events.json")
CALIBER = "single_v2"   # 单归属口径；口径不同的历史事件不再混在一起展示
WEIBO_DIR = os.path.join(DATA_DIR, "weibo")


def _weibo_history(date, days=7):
    """近 N 日各资产的微博条数均值"""
    acc = {}
    if not os.path.isdir(WEIBO_DIR):
        return acc
    files = [f[:-5] for f in os.listdir(WEIBO_DIR) if f.endswith(".json") and f[:-5] < date]
    for d in sorted(files)[-days:]:
        obj = read_json(os.path.join(WEIBO_DIR, d + ".json")) or {}
        if obj.get("caliber") != "single_v2":      # 口径不同不能当基线
            continue
        for aid, v in (obj.get("by_asset") or {}).items():
            acc.setdefault(aid, []).append(float(v.get("count") or 0))
    return {k: (sum(v) / len(v)) for k, v in acc.items() if v}


def _date_minus(date, n):
    return (_date.fromisoformat(date) - timedelta(days=n)).isoformat()


def detect(ref, date, cfg):
    """按三条规则生成事件（不写盘）"""
    ecfg = (cfg.get("events") or {})
    r1 = ecfg.get("asset_rules", {}).get("news_surge", {}) or {}
    r2 = ecfg.get("asset_rules", {}).get("weibo_surge", {}) or {}
    r3 = ecfg.get("asset_rules", {}).get("important_cluster", {}) or {}

    # 用完整列表，不能只看展示用的前 12 个，否则排 13 名的资产永远不发事件
    nblk = ref.get("news") or {}
    wblk = ref.get("weibo") or {}
    news = {x["id"]: x for x in (nblk.get("by_asset_all") or nblk.get("by_asset") or [])}
    weibo = {x["id"]: x for x in (wblk.get("by_asset") or [])}
    wavg = _weibo_history(date, days=int(r2.get("baseline_days", 7)))

    from asset_dict import BROAD_IDS

    out = []
    for aid in (set(news) | set(weibo)) - BROAD_IDS:
        n = news.get(aid) or {}
        w = weibo.get(aid) or {}
        rules, facts = [], []

        cnt = int(n.get("count") or 0)
        inst = int(n.get("inst_count") or 0)
        delta = n.get("delta")
        if cnt >= int(r1.get("min_count", 6)) and inst >= int(r1.get("min_inst", 3)):
            if delta is None:
                # 没有可比值（口径切换/首日）时，用条数下限兜底，避免事件库整天空着
                if cnt >= int(r1.get("cold_start_count", 6)):
                    rules.append("消息面突增")
                    facts.append("%d 条报道 / %d 家机构" % (cnt, inst))
            elif delta >= float(r1.get("min_delta_pct", 50)):
                rules.append("消息面突增")
                facts.append("%d 条报道（较昨日 %+d）/ %d 家机构" % (cnt, delta, inst))

        wc = int(w.get("count") or 0)
        avg = wavg.get(aid)
        if wc >= int(r2.get("min_count", 8)):
            if avg and wc >= float(r2.get("ratio", 2.0)) * avg:
                rules.append("讨论骤增")
                facts.append("微博 %d 条（近 7 日均 %.1f）" % (wc, avg))
            elif avg is None and wc >= int(r2.get("cold_start_count", 10)):
                # 基线还没建立（单归属口径从 12-02 起算），只能按绝对条数判定，
                # 用「讨论活跃」而不是「骤增」，避免把「没有基线」说成「翻倍」
                rules.append("讨论活跃")
                facts.append("微博 %d 条（基线建立中）" % wc)

        imp = int(n.get("important") or 0)
        if imp >= int(r3.get("min_important", 3)):
            rules.append("重要快讯")
            facts.append("财联社标红重要快讯 %d 条" % imp)

        if not rules:
            continue
        name = n.get("name") or w.get("name") or aid
        out.append({
            "date": date, "caliber": CALIBER, "asset_id": aid, "asset": name,
            "rules": rules, "facts": facts,
            "stats": {"news": cnt, "insts": inst, "weibo": wc,
                      "important": imp, "news_delta": delta},
            "tone": n.get("ai", {}).get("tone") if n.get("ai") else (w.get("tone") or ""),
            "title": "；".join(facts),
        })
    out.sort(key=lambda x: (-len(x["rules"]), -x["stats"]["news"]))
    return out


def llm_titles(cfg, events, top=8):
    """给前 N 条事件补一句人话标题（失败则保留规则文本）"""
    if not events:
        return events
    try:
        from llm_chain import LLMChain, parse_json

        ch = LLMChain(cfg, "extract")
        if not ch.available:
            return events
    except Exception:
        return events

    sys_p = "你是财经编辑，只输出 JSON 数组，不要解释。"
    for i, e in enumerate(events[:top]):
        user = ("资产：%s\n触发：%s\n事实：%s\n\n"
                "背景：「标红」指财联社编辑给重要程度高的电报做的标记，只代表消息重要，"
                "不代表风险警示或利空，标题里不要出现「预警/警报/风险/警戒/危险」等词。\n"
                "用一句不超过 26 字的中文概括这个事件，不要用「今日」「该资产」开头，直接说结论。"
                "只输出 JSON：{\"t\":\"...\"}" % (e["asset"], "、".join(e["rules"]), e["title"]))
        try:
            txt, _ = ch.chat(sys_p, user, max_tokens=120, tag="事件标题·%s" % e["asset"])
            obj = parse_json(txt, expect="object")
            t = str(obj.get("t") or "").strip()[:40]
            if t:
                e["title_llm"] = t
        except Exception:
            continue
    return events


def update(ref, date, cfg, keep=200):
    """检测 + 写盘（events.json 的 asset_events 数组）"""
    events = detect(ref, date, cfg)
    events = llm_titles(cfg, events)

    store = read_json(EVENTS_PATH, default={"version": 4, "events": [], "breakouts": [],
                                            "asset_events": []}) or {}
    kept = [x for x in (store.get("asset_events") or [])
            if x.get("date") != date and x.get("caliber") == CALIBER]
    kept.extend(events)
    kept.sort(key=lambda x: x.get("date") or "", reverse=True)
    store["asset_events"] = kept[:keep]
    store["updated"] = date
    store["version"] = max(int(store.get("version") or 3), 4)
    write_json(EVENTS_PATH, store, indent=None)

    if events:
        log("  ✅ 资产事件：%d 条（%s）" % (len(events), "、".join(e["asset"] for e in events[:4])))
    else:
        log("  ○ 资产事件：今日无触发（门槛未达）")
    return events


if __name__ == "__main__":
    import json
    import io

    from common import load_config, load_secrets

    load_secrets()
    cfg = load_config()
    ref = json.load(io.open("docs/latest.json", encoding="utf-8"))["reference"]
    date = json.load(io.open("docs/latest.json", encoding="utf-8"))["date"]
    ev = detect(ref, date, cfg)
    print("触发 %d 条" % len(ev))
    for e in ev[:6]:
        print("  ", e["asset"], "|", "、".join(e["rules"]), "|", e["title"])
