# -*- coding: utf-8 -*-
"""
xhs-heat · news_flow.py
消息面：券商研报 + 财经快讯 → 资产级「消息密度」与「机构覆盖」

实测（2026-12-01）：
  东财研报·策略 50 条 命中 88%、宏观 50 条
  财联社 看盘/基金/加红 各 15 条，命中 80%/73%/67%
  Readhub 财经快讯 30 条 命中 47%
  华尔街见闻 100 条 命中 43% —— 与财联社重复度高，已决定不接

口径：这里是「被报道次数」，不是「被讨论次数」，与微博/抖音不能混算。

v2（2026-12-02）三处修正：
  1. 日期窗：研报会一直挂在列表里（实测 50 条跨 4 天），统一只留 T-1 与 T
  2. 单归属：一条消息只算给「最贴切」的一个资产（旧逻辑一篇宏观研报同时算给六个资产，
     导致榜单永远是 A股大盘/创业板/科创50 这几个，且计数虚高 2–3 倍）
  3. 保留 pool（标题+归属+机构+来源）供 LLM 提「今日主题」；词典认不出的
     热点词（稀土永磁/华为产业链/MLCC）由主题层补上，不再静默丢弃
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rss_util  # noqa: E402
from common import DATA_DIR, log, now_cn, read_json, write_json  # noqa: E402

SNAP_DIR = os.path.join(DATA_DIR, "news")
CALIBER = "single_v2"      # 2026-12-02 起：日期窗 + 单归属。口径变了就不算环比
BJ = timezone(timedelta(hours=8))

INST_RE = re.compile(r"^[\[【]([^\]】]{2,12})[\]】]\s*")


def _pub_dt(raw):
    """RSS pubDate → 带时区的北京时间"""
    if not raw:
        return None
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BJ)
    except Exception:
        return None


def _publish_time(raw):
    d = _pub_dt(raw)
    return d.strftime("%m-%d %H:%M") if d else ""


def _cutoff(date, window_days):
    """只保留 [date-(win-1), date] 的内容，按北京时间 00:00 切"""
    d = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=BJ)
    return d - timedelta(days=max(0, int(window_days) - 1))


def _norm_title(t):
    """去机构前缀与标点，用于跨源去重（同一件事财联社和 readhub 都会发）"""
    t = INST_RE.sub("", t or "")
    t = re.sub(r"[，。！？、；：\s“”‘’（）()\-—…\.]+", "", t)
    return t[:40]


def clean_body(t, title=""):
    """研报/快讯的正文里混着 <p> 标签和转义标签，而且开头常重复标题。

    2026-12-02 实测：Readhub 的 description 是 `&lt;p&gt;统计…`，直接展示会露出「·p>」。
    """
    import html as _h

    t = re.sub(r"<script.*?</script>", " ", t or "", flags=re.S)
    t = re.sub(r"<br\s*/?>", " ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = _h.unescape(t)
    t = re.sub(r"<[^>]+>", " ", t)          # 转义出来的标签，再剥一次
    t = re.sub(r"\s+", " ", t).strip()

    # 去掉开头的【标题】重复段（与标题高度重合才去）
    m = re.match(r"^[【\[]([^】\]]{6,90})[】\]]\s*", t)
    if m and title:
        core = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", m.group(1))[:12]
        tcore = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", title)[:12]
        if core and (core == tcore or core[:8] in tcore or tcore[:8] in core):
            t = t[m.end():]
    return t.strip()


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

    window = int(ncfg.get("date_window_days", 2))
    cutoff = _cutoff(date, window)

    seen, feed_stat, failed = set(), [], []
    agg = {}
    pool = []
    total = 0
    inst_all = set()
    dropped_old = dropped_unattr = 0

    for f in feeds:
        res = rss_util.get(f["route"], cfg, with_time=True)
        if not res["ok"]:
            failed.append({"id": f["id"], "why": "；".join(res["errors"][:1])})
            feed_stat.append({"id": f["id"], "name": f["name"], "ok": False, "items": 0})
            log("   ✗ %-12s 取件失败" % f["name"])
            continue

        got = old = unatt = 0
        for it in res["items"]:
            # ① 日期窗：研报会挂好几天，过期的直接不要
            pub = _pub_dt(it.get("pub"))
            if pub and pub < cutoff:
                old += 1
                continue

            title = it.get("title") or ""
            text = it.get("text") or ""
            k = _norm_title(title) or _norm_title(text)
            if not k or k in seen:
                continue
            seen.add(k)

            # ② 单归属：只算给最贴切的一个资产；认不出的不进资产榜，但仍进主题池
            aid, _score, _cands = adict.pick_primary(title + " " + text, title)
            inst = _institution(title)
            sample = {
                "title": INST_RE.sub("", title)[:100] or title[:100],
                "text": clean_body(text, INST_RE.sub("", title))[:240],
                "src": f["name"],
                "kind": f.get("kind", "flash"),
                "time": _publish_time(it.get("pub")),
                "inst": inst,
                "url": it.get("link") or "",
            }
            # 主题池收全部条目（含词典认不出的），否则「稀土永磁」这类永远补不上
            pool.append({"i": len(pool) + 1, "title": sample["title"], "aid": aid,
                         "asset": adict.name_of(aid) if aid else "",
                         "inst": inst, "src": f["name"], "time": sample["time"],
                         "url": sample["url"], "text": sample["text"][:160]})

            if not aid:
                unatt += 1
                continue

            total += 1
            got += 1
            if inst:
                inst_all.add(inst)
            a = agg.setdefault(aid, {"id": aid, "name": adict.name_of(aid), "count": 0,
                                     "insts": set(), "sources": set(),
                                     "important": 0, "samples": []})
            a["count"] += 1
            a["sources"].add(f["name"])
            if inst:
                a["insts"].add(inst)
            if f.get("kind") == "important":
                a["important"] += 1
            a["samples"].append(sample)
        dropped_old += old
        dropped_unattr += unatt
        feed_stat.append({"id": f["id"], "name": f["name"], "ok": True, "items": got})
        log("   ✓ %-12s %2d 条 → 采用 %2d（过期 %d / 无归属 %d）"
            % (f["name"], len(res["items"]), got, old, unatt))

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
    from asset_dict import BROAD_IDS

    broad = [r["name"] for r in rows if r["id"] in BROAD_IDS]
    rows = [r for r in rows if r["id"] not in BROAD_IDS]

    # 快照 + 环比
    write_json(os.path.join(SNAP_DIR, "%s.json" % date),
               {"date": date, "items": total, "caliber": CALIBER,
                "by_asset": {r["id"]: {"count": r["count"], "insts": r["inst_count"]} for r in rows},
                "fetched_at": now_cn().isoformat(timespec="seconds")}, indent=None)
    prev = read_json(os.path.join(SNAP_DIR, "%s.json" % _yesterday(date)))
    # 口径不同（旧快照是多归属）不能直接比，否则切换日会出现假暴跌
    prev_map = ((prev or {}).get("by_asset") or {}) if (prev or {}).get("caliber") == CALIBER else {}
    for r in rows:
        old_n = (prev_map.get(r["id"]) or {}).get("count")
        r["prev_count"] = old_n
        r["delta"] = (r["count"] - old_n) if isinstance(old_n, int) else None

    log("  ✅ 消息面：%d 条（窗 %d 天）· 资产 %d 个 · 机构 %d 家 · 丢弃 过期%d/无归属%d"
        % (total, window, len(rows), len(inst_all), dropped_old, dropped_unattr))
    return {
        "ok": bool(rows),
        "items": total,
        "window_days": window,
        "by_asset": rows[:12],
        "by_asset_all": rows,
        "pool": pool[:120],
        "broad_excluded": broad[:6],
        "dropped_old": dropped_old,
        "dropped_unattributed": dropped_unattr,
        "feeds": feed_stat,
        "failures": failed,
        "institutions": len(inst_all),
        "note": "" if rows else "本期无命中",
    }


def _yesterday(date):
    from datetime import date as _d
    return (_d.fromisoformat(date) - timedelta(days=1)).isoformat()


if __name__ == "__main__":
    from asset_dict import AssetDict
    from common import load_config

    cfg = load_config()
    ad = AssetDict()
    out = build(cfg, ad)
    print("items", out["items"], "assets", len(out["by_asset"]), "insts", out["institutions"],
          "pool", len(out["pool"]))
    for r in out["by_asset"][:8]:
        print("   %-10s %2d 条 · 机构 %d · 源 %d · 重要 %d · 环比 %s"
              % (r["name"], r["count"], r["inst_count"], r["source_count"], r["important"], r["delta"]))
