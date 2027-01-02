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
v3（2026-12-16，polo 决策）收紧单归属，治「铜/机器人被综述误伤」：
  - 研报（kind=report）**一律只认标题命中**（强别名），正文罗列板块再多也不算
  - 快讯/加红：标题有强别名命中→只在标题命中资产里选；标题没有→必须「强别名合计提及≥3 次
    且有强命中的候选资产≤2 个」才归属，否则无归属进主题池
  - 弱别名（有色/国产替代/利率/恒生/医药/国防/IDC/老黄/大饼/马斯克）不能单独定归属
    （别名表不动，微博口语仍用）
  - sample 带 hit（命中别名×次数）与围绕命中位置截取的正文片段，页面可核对「为什么归它」
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rss_util  # noqa: E402
from common import DATA_DIR, log, now_cn, prev_snapshot_date, read_json, write_json  # noqa: E402

SNAP_DIR = os.path.join(DATA_DIR, "news")
CALIBER = "single_v3"      # 2026-12-16 起：研报只认标题 + 快讯正文门槛 + 弱别名不定归属。口径变了不算环比
BJ = timezone(timedelta(hours=8))

INST_RE = re.compile(r"^[\[【]([^\]】]{2,12})[\]】]\s*")


def _ev_score(rec):
    """证据分：最长强别名长度系数 × 强命中次数 × 0.9 × 标题命中 1.6 × 泛指 0.25"""
    from asset_dict import BROAD_IDS

    lf = max(rec["longest"] - 1, 1)
    sc = lf * rec["strong"] * 0.9 * (1.6 if rec["title_aliases"] else 1.0)
    if rec["id"] in BROAD_IDS:
        sc *= 0.25
    return sc


def _attribute(adict, text, title, kind):
    """单归属（v3）：返回 (选中的 ev 记录 或 None, 全部 ev 字典)"""
    ev = adict.news_evidence(text, title)
    if not ev:
        return None, ev
    # ① 标题命中（强别名）优先：只在标题命中的资产里选
    th = [r for r in ev.values() if r["title_aliases"]]
    if th:
        return max(th, key=lambda r: (_ev_score(r), r["strong"])), ev
    # ② 研报：标题没命中 → 不归属（综述/周报/日报不硬塞给某个板块）
    if kind == "report":
        return None, ev
    # ③ 快讯：仅凭正文时要有足够证据——强别名合计 ≥3 次 且 有强命中的候选资产 ≤2 个
    strongs = [r for r in ev.values() if r["strong"] > 0]
    if not strongs:
        return None, ev
    best = max(strongs, key=lambda r: (_ev_score(r), r["strong"]))
    if best["strong"] >= 3 and len(strongs) <= 2:
        return best, ev
    return None, ev


def _hit_preview(ev, body):
    """返回 (命中标记 '别名×次数', 围绕命中处的正文片段)"""
    aliases = ev.get("aliases") or {}
    if not aliases:
        return "", body[:240]
    # 优先展示标题命中的别名，否则取命中次数最多的别名
    alias = None
    for a in sorted(ev.get("title_aliases") or []):
        if aliases.get(a):
            alias = a
            break
    if not alias:
        alias = max(aliases.items(), key=lambda kv: kv[1])[0]
    cnt = aliases.get(alias, 0)
    low = body.lower()
    i = low.find(alias.lower())
    if i < 0:
        return "%s×%d" % (alias, cnt), body[:240]
    s = max(0, i - 70)
    e = min(len(body), i + len(alias) + 130)
    snip = ("…" if s > 0 else "") + body[s:e] + ("…" if e < len(body) else "")
    return "%s×%d" % (alias, cnt), snip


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

    # 2027-01-02 交易日门控：非交易日不产出，窗口要覆盖到「上一份快照」而不是固定 2 个日历日
    # （周一上一份是周五；窗口 = 周五~周一 共 4 天，避免周六/周五晚的研报快讯被漏掉）
    base_window = int(ncfg.get("date_window_days", 2))
    prev_date = prev_snapshot_date(SNAP_DIR, date)
    gap = 1
    if prev_date:
        try:
            gap = (datetime.strptime(str(date)[:10], "%Y-%m-%d")
                   - datetime.strptime(prev_date, "%Y-%m-%d")).days
        except Exception:
            gap = 1
    window = max(base_window, int(gap) + 1)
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

            # ② 单归属（v3）：研报只认标题；快讯标题优先+正文门槛；认不出的进主题池
            kind = f.get("kind", "flash")
            best, _ev = _attribute(adict, title + " " + text, title, kind)
            aid = best["id"] if best else None
            inst = _institution(title)
            body_clean = clean_body(text, INST_RE.sub("", title))
            hit_txt, snip = _hit_preview(best, body_clean) if best else ("", body_clean[:240])
            sample = {
                "title": INST_RE.sub("", title)[:100] or title[:100],
                "text": snip,
                "hit": hit_txt,
                "src": f["name"],
                "kind": kind,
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
    prev = read_json(os.path.join(SNAP_DIR, "%s.json" % prev_date)) if prev_date else None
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
