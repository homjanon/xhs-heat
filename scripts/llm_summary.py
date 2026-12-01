# -*- coding: utf-8 -*-
"""
xhs-heat · llm_summary.py
把「批量条目 → 人话」的活交给 LLM（确定性计算一律不交给它）

三个任务（2026-12-01 实测 Agnes 2.1–2.3s/次，JSON 可直接解析）：
  ① 资产消息摘要：该资产当日 8 条报道 → 3 点要点 + 多空倾向 + 一句「最值得盯的」
  ② 今日主线：概念 Top8 + ETF Top5 + 消息面 Top5 → 一句话（≤60 字）
  ③ 出圈误判过滤：抖音/微博热搜条目 → 是否财经（分批 10 条）

设计要点：
  - 结果落 docs/data/summary/{date}.json，同日重跑不重复调用
  - 任何一项失败 → 该字段为 None，页面只显示原文条目，不阻塞出报
  - 429 由 LLMChain 冷却重试；最终全失败则静默降级
"""

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import DATA_DIR, log, now_cn, read_json, write_json  # noqa: E402
from llm_chain import LLMChain, parse_json  # noqa: E402

SNAP_DIR = os.path.join(DATA_DIR, "summary")

SUM_SYS = ("你是 A 股资讯编辑，擅长把多条报道压成可读要点。"
           "只输出 JSON，不要解释，不要 markdown 代码块。")

SUM_TPL = """【资产】{name}
【今日报道】（共 {n} 条，已按重要度排序）
{items}

请输出 JSON：
{{"points":["要点1，不超过22字","要点2","要点3"],
 "tone":"偏多|偏空|中性",
 "watch":"最值得盯的一句，不超过22字"}}
要求：要点只写事实与数字，不要评价；三条不要重复；看不出倾向就填中性。"""

LINE_SYS = "你是财经日报主编，只输出一句话，不要解释。"
LINE_TPL = """今日数据：
【概念热度】{concepts}
【ETF 成交】{etf}
【消息面】{news}

用一句话（不超过 55 字）概括今天 A 股的主线，不要用「今天」「整体」开头，直接说结论。"""

FILTER_SYS = "你是财经编辑，只输出 JSON 数组，不要解释。"
FILTER_TPL = """判断下列热搜词条是否与「投资标的（股票/基金/ETF/板块/大宗商品）」相关。
{items}

只输出 JSON 数组，每项 {{"i":序号,"fin":true/false}}。娱乐、公益、明星八卦、旅游生活一律 false。"""


def _pace(cfg):
    """相邻调用间隔：Agnes 的 RPM 很紧，21 次连打会 429（2026-12-01 实测）"""
    time.sleep(float(((cfg.get("lanes", {}).get("reference", {}).get("llm") or {}).get("interval_s", 0.9))))


def _chain(cfg):
    try:
        ch = LLMChain(cfg, "extract")
        return ch if ch.available else None
    except Exception:
        return None


def _items_text(samples, limit=8):
    lines = []
    for i, s in enumerate(samples[:limit], 1):
        t = (s.get("title") or s.get("text") or "")[:60]
        b = (s.get("text") or "")[:110]
        if b and b != t:
            lines.append("%d. %s｜%s" % (i, t, b))
        else:
            lines.append("%d. %s" % (i, t))
    return "\n".join(lines)


def summarize_assets(cfg, news, date, top=10):
    """① 资产消息摘要；返回 {aid: {points, tone, watch}}"""
    cache_path = os.path.join(SNAP_DIR, "%s.json" % date)
    cache = read_json(cache_path, default={}) or {}
    rows = (news.get("by_asset") or [])[:top]
    if not rows:
        return {}

    ch = _chain(cfg)
    todo = [r for r in rows if r["id"] not in (cache.get("assets") or {})]
    if not ch:
        return (cache.get("assets") or {})

    out = dict(cache.get("assets") or {})
    ok = fail = 0
    for r in todo:
        user = SUM_TPL.format(name=r["name"], n=r["count"], items=_items_text(r.get("samples") or []))
        _pace(cfg)
        try:
            txt, used = ch.chat(SUM_SYS, user, max_tokens=500)
            obj = parse_json(txt, expect="object")
            pts = [str(x)[:30] for x in (obj.get("points") or []) if str(x).strip()][:3]
            if not pts:
                raise ValueError("空要点")
            out[r["id"]] = {"points": pts,
                            "tone": obj.get("tone") if obj.get("tone") in ("偏多", "偏空", "中性") else "中性",
                            "watch": str(obj.get("watch") or "")[:40],
                            "model": used}
            ok += 1
        except Exception as e:
            fail += 1
            log("   ⚠️ 摘要失败 %s：%s" % (r["name"], str(e)[:60]))

    cache["assets"] = out
    cache["date"] = date
    cache["updated"] = now_cn().isoformat(timespec="seconds")
    write_json(cache_path, cache, indent=None)
    log("  ✅ LLM 资产摘要：%d 条成功 / %d 失败（缓存 %d）" % (ok, fail, len(out)))
    return out


def daily_line(cfg, concepts, etf, news, date):
    """② 今日主线一句话"""
    cache_path = os.path.join(SNAP_DIR, "%s.json" % date)
    cache = read_json(cache_path, default={}) or {}
    if cache.get("line"):
        return cache["line"]

    ch = _chain(cfg)
    if not ch:
        return None

    cs = "、".join("%s(%d只%s)" % (c["name"], c["count"],
                                   ("%+.1f%%" % c["avg_chg"]) if c.get("avg_chg") is not None else "")
                   for c in (concepts or [])[:8])
    es = "、".join("%s(%+.1f%%,%.0f亿)" % (x["name"], x.get("pct") or 0, x.get("amount_yi") or 0)
                   for x in (etf.get("rows") or [])[:5])
    ns = "、".join("%s(%d条/%d家)" % (x["name"], x["count"], x.get("inst_count") or 0)
                   for x in (news.get("by_asset") or [])[:5])
    user = LINE_TPL.format(concepts=cs, etf=es, news=ns)
    for attempt in (1, 2):
        _pace(cfg)
        try:
            txt, used = ch.chat(LINE_SYS, user, max_tokens=120)
            line = (txt or "").strip().strip('"').replace("\n", " ")[:80]
            if not line:
                raise ValueError("空输出")
            cache["line"] = line
            cache["line_model"] = used
            cache["date"] = date
            write_json(cache_path, cache, indent=None)
            log("  ✅ LLM 今日主线：%s" % line)
            return line
        except Exception as e:
            if attempt == 2:
                log("   ⚠️ 主线生成失败（已重试）：%s" % str(e)[:60])
                return None
            time.sleep(3)


def filter_breakouts(cfg, items, batch=20):
    """③ 出圈条目是否财经；失败则原样返回（宁可多留，不可漏）"""
    if not items:
        return items, "empty"
    ch = _chain(cfg)
    if not ch:
        return items, "no-llm"

    kept, dropped = [], 0
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        lines = "\n".join("%d. %s" % (j + 1, x["word"]) for j, x in enumerate(chunk))
        _pace(cfg)
        try:
            txt, _ = ch.chat(FILTER_SYS, FILTER_TPL.format(items=lines), max_tokens=400)
            arr = parse_json(txt, expect="array")
            flags = {int(x["i"]): bool(x.get("fin")) for x in arr if isinstance(x, dict) and "i" in x}
            for j, x in enumerate(chunk, 1):
                fin = flags.get(j, True)
                # 有资产匹配的（kind=asset）一律保留——宁可多留，不可漏掉真财经
                if fin or x.get("kind") == "asset":
                    kept.append(x)
                else:
                    dropped += 1
        except Exception:
            kept.extend(chunk)               # 这批失败就整批保留
    if dropped:
        log("  ✅ LLM 出圈过滤：剔除 %d 条非财经（保留 %d）" % (dropped, len(kept)))
    return kept, "ok"


def enrich(cfg, ref, date, top=10):
    """在主流程里调用：就地补充 AI 摘要 / 主线 / 过滤出圈"""
    lcfg = (cfg.get("lanes", {}).get("reference", {}).get("llm") or {})
    if not lcfg.get("enabled", True):
        return ref

    news = ref.get("news") or {}
    assets = summarize_assets(cfg, news, date, top=int(lcfg.get("summary_top", top)))
    for r in (news.get("by_asset") or []):
        if r["id"] in assets:
            r["ai"] = assets[r["id"]]
    news["ai_enabled"] = bool(assets)

    ref["ai_line"] = daily_line(cfg, ref.get("concepts"), ref.get("etf") or {}, news, date)

    if lcfg.get("filter_breakout", True):
        for key in ("douyin", "weibo_breakout"):
            block = ref.get(key) or {}
            items = block.get("items") or []
            if items:
                kept, how = filter_breakouts(cfg, items)
                block["items"] = kept
                block["filtered"] = how
                block["dropped"] = len(items) - len(kept)
    return ref


if __name__ == "__main__":
    from common import load_config, load_secrets

    load_secrets()
    cfg = load_config()
    demo_news = {"by_asset": [{"id": "A_SHARE", "name": "A股大盘", "count": 45, "inst_count": 23,
                               "samples": [{"title": "央行开展1万亿元买断式逆回购", "text": "期限3个月，净投放超预期"},
                                           {"title": "国常会部署资本市场逆周期调节", "text": "明确资本市场事关经济发展大局"}]}]}
    print(json.dumps(summarize_assets(cfg, demo_news, "test-day", top=1), ensure_ascii=False, indent=1))
    print("line:", daily_line(cfg, [{"name": "CPO", "count": 12, "avg_chg": 11.2}],
                              {"rows": [{"name": "创业板ETF", "pct": 11.4, "amount_yi": 220}]},
                              demo_news, "test-day-2"))
