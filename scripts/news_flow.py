# -*- coding: utf-8 -*-
"""
xhs-heat · news_flow.py
消息面：券商研报 + 财经快讯 → 资产级「消息密度」与「机构覆盖」

实测（2026-12-01）：
  东财研报·策略 50 条 命中 88%（27 个资产）、宏观 50 条
  财联社 看盘/基金/加红 各 15 条，命中 80%/73%/67%
  Readhub 财经快讯 30 条 命中 47%
  华尔街见闻 100 条 命中 43% —— 与财联社重复度高，已决定不接

口径：这里是「被报道次数」，不是「被讨论次数」，与微博/抖音不能混算。
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rss_util  # noqa: E402
from common import DATA_DIR, log, now_cn, read_json, write_json  # noqa: E402

SNAP_DIR = os.path.join(DATA_DIR, "news")

INST_RE = re.compile(r"^[\[【]([^\]】]{2,12})[\]】]\s*")


def _publish_time(raw):
    """RSS pubDate → 北京时间 HH:MM（当天只显示时分，跨天带日期）"""
    if not raw:
        return ""
    try:
        from datetime import datetime, timezone, timedelta
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def _norm_title(t):
    """去机构前缀与标点，用于跨源去重（同一件事财联社和 readhub 都会发）"""
    t = INST_RE.sub("", t or "")
    t = re.sub(r"[，。！？、；：\s“”‘’（）()\-—…\.]+", "", t)
    return t[:40]


def _institution(title):
    m = INST_RE.match(title or "")
    return m.group(1) if m else ""


def build(cfg, adict, date=None, limit_feeds=None):
    date = date or now_cn().strftime("%Y-%m-%d")
    ncfg = cfg["lanes"]["reference"].get("news") or {}
    if not ncfg.get("enabled", True):
        return {"ok": False, "note": "未启用", "by_asset": [], "items": 0}

    feeds = list(ncfg.get("feeds") or [])
    if limit_feeds:
        feeds = feeds[:limit_feeds]

    seen, feed_stat, failed = set(), [], []
    agg = {}
    total = 0
    inst_all = set()

    for f in feeds:
        res = rss_util.get(f["route"], cfg, with_time=True)
        if not res["ok"]:
            failed.append({"id": f["id"], "why": "；".join(res["errors"][:1])})
            feed_stat.append({"id": f["id"], "name": f["name"], "ok": False, "items": 0})
            log("   ✗ %-12s 取件失败" % f["name"])
            continue

        got = 0
        for it in res["items"]:
            title = it.get("title") or ""
            text = it.get("text") or ""
            k = _norm_title(title) or _norm_title(text)
            if not k or k in seen:
                continue
            seen.add(k)
            total += 1
            got += 1
            inst = _institution(title)
            if inst:
                inst_all.add(inst)
            m = adict.match(title + " " + text)
            aids = [x["id"] for x in m["matched"] if adict.is_investable(x["id"])]
            for aid in aids:
                a = agg.setdefault(aid, {"id": aid, "name": adict.name_of(aid), "count": 0,
                                         "insts": set(), "sources": set(),
                                         "important": 0, "samples": []})
                a["count"] += 1
                a["sources"].add(f["name"])
                if inst:
                    a["insts"].add(inst)
                if f.get("kind") == "important":
                    a["important"] += 1
                a["samples"].append({
                    "title": title[:100],
                    "text": re.sub(r"\s+", " ", text or "")[:260],
                    "src": f["name"],
                    "kind": f.get("kind", "flash"),
                    "time": _publish_time(it.get("pub")),
                    "inst": inst,
                    "url": it.get("link") or "",
                })
        feed_stat.append({"id": f["id"], "name": f["name"], "ok": True, "items": got})
        log("   ✓ %-12s %2d 条（去重后新增 %d）" % (f["name"], len(res["items"]), got))

    KIND_W = {"important": 0, "report": 1, "flash": 2}
    rows = []
    for a in agg.values():
        a["samples"].sort(key=lambda x: (KIND_W.get(x["kind"], 9), x["time"] or ""), reverse=False)
        a["samples"] = a["samples"][:8]
        a["inst_count"] = len(a["insts"])
        a["source_count"] = len(a["sources"])
        a["insts"] = sorted(a["insts"])[:4]
        a["sources"] = sorted(a["sources"])
        rows.append(a)
    rows.sort(key=lambda x: (-x["count"], -x["inst_count"]))

    # 快照 + 环比
    write_json(os.path.join(SNAP_DIR, "%s.json" % date),
               {"date": date, "items": total,
                "by_asset": {r["id"]: {"count": r["count"], "insts": r["inst_count"]} for r in rows},
                "fetched_at": now_cn().isoformat(timespec="seconds")}, indent=None)
    prev = read_json(os.path.join(SNAP_DIR, "%s.json" % _yesterday(date)))
    prev_map = ((prev or {}).get("by_asset") or {})
    for r in rows:
        old = (prev_map.get(r["id"]) or {}).get("count")
        r["prev_count"] = old
        r["delta"] = (r["count"] - old) if isinstance(old, int) else None

    log("  ✅ 消息面：%d 条（去重后）· 覆盖 %d 个资产 · 机构 %d 家 · 失败源 %d"
        % (total, len(rows), len(inst_all), len(failed)))
    return {
        "ok": bool(rows),
        "items": total,
        "by_asset": rows[:12],
        "feeds": feed_stat,
        "failures": failed,
        "institutions": len(inst_all),
        "note": "" if rows else "本期无命中",
    }


def _yesterday(date):
    from datetime import date as _d
    from datetime import timedelta
    return (_d.fromisoformat(date) - timedelta(days=1)).isoformat()


if __name__ == "__main__":
    from asset_dict import AssetDict
    from common import load_config

    cfg = load_config()
    ad = AssetDict()
    out = build(cfg, ad)
    print("items", out["items"], "assets", len(out["by_asset"]), "insts", out["institutions"])
    for r in out["by_asset"][:6]:
        print("   %-10s %2d 条 · 机构 %d · 源 %d · 重要 %d"
              % (r["name"], r["count"], r["inst_count"], r["source_count"], r["important"]))
