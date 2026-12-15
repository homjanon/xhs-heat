# -*- coding: utf-8 -*-
"""
xhs-heat · weibo_hot.py
社媒侧：微博关键词搜索（替代已放弃的小红书）

实测（2026-12-01）：
  - /weibo/keyword/:kw 固定 10 条/词，不可分页；15 词命中资产率 78–100%
  - **路由不返回互动数**（转发/评论/点赞），所以 v3 的「深度」维度在这里不可用，
    社媒侧只做：讨论条数 + 去重作者数 + 词面多空倾向
  - /weibo/search/hot 返回 52 条热搜，财经稀疏（约 2/52），只进「出圈层」

2026-12-15：词表删「红利」（娱乐噪声）、「美股」（泛指白搜），补 券商/创新药/英伟达；
  每轮 13 核心词 + 2 动态槽（≤15 词），由 rss_util 分摊到 3 台可用实例（逐词轮询 + 429 冷却拉黑）。

合规：只用公开路由，不登录、不写操作、不限速冲击（词间 1.2s）。
"""

import hashlib
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rss_util  # noqa: E402
from common import DATA_DIR, log, now_cn, write_json  # noqa: E402

SNAP_DIR = os.path.join(DATA_DIR, "weibo")
CALIBER = "single_v2"      # 单归属 + 指纹去重；口径变了不参与基线

# 财经信号词：用于热搜里挑出财经条目（热搜没有资产标签）
# 只用「强财经词」：单字（股/跌/涨/价/车）会把「沙溢一股老人味」这种误收进来
FIN_WORDS = ["A股", "港股", "美股", "股市", "个股", "板块", "基金", "ETF", "债券", "国债",
             "利率", "降息", "加息", "降准", "央行", "证监会", "国常会", "汇率", "人民币",
             "关税", "涨停", "跌停", "楼市", "房价", "金价", "黄金", "白银", "原油",
             "比特币", "以太坊", "GDP", "CPI", "PMI", "通胀", "半导体", "芯片", "算力",
             "新能源", "光伏", "储能", "军工", "创新药", "稀土", "解禁", "IPO", "降税"]


# 广告/营销：微博搜索里混着大量「厂家推荐」「供应商评估」，会污染半导体/PCB 这类词
AD_RE = re.compile(r"(厂家推荐|厂家直销|供应商评估|批发|代工|来图定制|报价单|多少钱一|"
                   r"招代理|加微信|加微|私信我|包邮|限时优惠|促销|招聘|诚聘|课程报名|"
                   r"开户返佣|免费领取|扫码进群|干货资料)")

# 近重复：同一条内容被多个号搬运，用正文前 24 个字符做指纹
FP_LEN = 24


def _fingerprint(text):
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")[:FP_LEN]


def _author_of(item):
    """微博 keyword 的 title 形如「作者: 正文」，description 里有 <a>作者</a>"""
    t = item.get("title") or ""
    m = re.match(r"^(.{1,20}?)[:：]\s*", t)
    if m:
        return m.group(1).strip()
    return (item.get("creator") or "").strip()


def _hash(s):
    return hashlib.sha1((s or "").encode("utf-8")).hexdigest()[:10]


def clean_text(t):
    """微博 description 里既有真标签也有转义标签（&lt;a&gt;），必须先解实体再剥一次。"""
    import html as _h

    t = re.sub(r"<script.*?</script>", " ", t or "", flags=re.S)
    t = re.sub(r"<br\s*/?>", " ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = _h.unescape(t)
    t = re.sub(r"<[^>]+>", " ", t)          # 二次剥：转义出来的标签
    t = re.sub(r"//weibo\.com/\S+", " ", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"\[\+?\d+\]", " ", t)          # 图片占位 [+3]
    return re.sub(r"\s+", " ", t).strip()


def _body(item):
    """去掉开头的「作者:」，保留正文"""
    t = clean_text(item.get("text") or "")
    t = re.sub(r"^.{1,20}?\s*[:：]\s*", "", t).strip()
    return t or clean_text(item.get("title") or "")


def fetch_keyword(kw, cfg, timeout=12):
    route = cfg["lanes"]["reference"]["weibo"].get("route", "/weibo/keyword/") + kw
    return rss_util.get(route, cfg, timeout=timeout, with_time=True)


def fetch_hot(cfg, timeout=12):
    route = cfg["lanes"]["reference"]["weibo"].get("hot_route", "/weibo/search/hot")
    return rss_util.get(route, cfg, timeout=timeout, with_time=True)


def _classify(text, pos, neg):
    p = sum(1 for w in pos if w in text)
    n = sum(1 for w in neg if w in text)
    if p > n:
        return "偏多"
    if n > p:
        return "偏空"
    return "中性"


# 动态词过滤：概念标签里的市场标签噪声（这些词搜微博只会抓到标签水贴）
DYN_STOP = ("概念", "指数", "融资", "融券", "龙头", "板块", "股", "券商金股", "白马",
            "MSCI", "标普", "富时", "北交所", "科创板", "创业板", "沪深300")


def pick_dynamic_keywords(concepts, wcfg, core=None):
    """从今日概念热度里选动态搜索词（polo 2026-12-09：词表随两榜概念标签增量更新）。

    - 只选「搜索友好」的概念名：2-6 字、不带概念/指数/融资等标签噪声、不与核心词互相包含
    - 按 count 降序取 dynamic_slots 个；不足就少用，核心词永远在
    """
    slots = int(wcfg.get("dynamic_slots", 3))
    core = core or (wcfg.get("keywords") or [])
    out = []
    for c in (concepts or []):
        w = re.sub(r"[（(].*?[)）]", "", str(c.get("name") or "")).strip()
        w = w[:-2] if w.endswith("概念") else w
        if not (2 <= len(w) <= 6):
            continue
        if any(x in w for x in DYN_STOP) or any(x in w for x in DYN_STOP if len(x) > 1 and w in x):
            continue
        if w in core or any(w in k or k in w for k in core):
            continue
        if w in out:
            continue
        out.append(w)
        if len(out) >= slots:
            break
    return out


def build(cfg, adict, date=None, limit_keywords=None, dynamic=None):
    date = date or now_cn().strftime("%Y-%m-%d")
    wcfg = cfg["lanes"]["reference"].get("weibo") or {}
    if not wcfg.get("enabled", True):
        return {"ok": False, "note": "未启用", "by_asset": [], "notes": 0}

    keywords = list(wcfg.get("keywords") or [])
    if dynamic:
        # 动态槽：今日概念热度补位（词表随两榜概念标签增量变化）
        keywords += [w for w in dynamic if w not in keywords]
    if limit_keywords:
        keywords = keywords[:limit_keywords]
    pos = wcfg.get("pos_words") or []
    neg = wcfg.get("neg_words") or []
    gap = float(wcfg.get("interval_s", 1.2))

    seen, fps, notes, fail = set(), set(), [], []
    dropped = {"dup_link": 0, "dup_text": 0, "ad": 0, "unattributed": 0}
    per_kw = {}
    for i, kw in enumerate(keywords, 1):
        res = fetch_keyword(kw, cfg)
        if not res["ok"]:
            fail.append({"kw": kw, "why": "；".join(res["errors"][:1])})
            per_kw[kw] = 0
            continue
        got = 0
        for it in res["items"]:
            link = it.get("link") or ""
            key = link or (it.get("title") or "")[:40]
            if key in seen:                       # 同一原帖被多个关键词搜到
                dropped["dup_link"] += 1
                continue
            seen.add(key)

            text = _body(it)
            if not text or AD_RE.search(text):     # 广告/营销直接丢
                dropped["ad"] += 1
                continue
            fp = _fingerprint(text)
            if fp and fp in fps:                   # 同内容多号搬运，只留一条
                dropped["dup_text"] += 1
                continue
            if fp:
                fps.add(fp)

            # 单归属：一条微博只算给最贴切的那个资产（旧实现一条会计入 20+ 资产）
            aid, _score, _c = adict.pick_primary(text)
            if not aid:
                dropped["unattributed"] += 1
                continue

            notes.append({
                "id": _hash(key),
                "kw": kw,
                "text": text[:220],
                "author": _author_of(it),
                "time": _fmt_time(it.get("pub")),
                "url": link,
                "asset": aid,
                "tone": _classify(text, pos, neg),
            })
            got += 1
        per_kw[kw] = got
        log("   [%2d/%d] %-8s %2d 条 → 采用 %d" % (i, len(keywords), kw, len(res["items"]), got))
        time.sleep(gap)

    # 按资产聚合（每条只进一个资产）
    agg = {}
    for n in notes:
        aid = n["asset"]
        a = agg.setdefault(aid, {"id": aid, "name": adict.name_of(aid),
                                 "count": 0, "authors": set(), "pos": 0, "neg": 0,
                                 "samples": []})
        a["count"] += 1
        a["authors"].add(n["author"])
        if n["tone"] == "偏多":
            a["pos"] += 1
        elif n["tone"] == "偏空":
            a["neg"] += 1
        a["samples"].append({"text": n["text"][:220], "url": n["url"],
                             "time": n["time"], "kw": n["kw"], "author": n["author"]})

    min_count = int(wcfg.get("min_count", 3))
    from asset_dict import BROAD_IDS

    rows = []
    for a in agg.values():
        a["author_count"] = len(a["authors"])
        a.pop("authors", None)
        a["tone"] = ("偏多" if a["pos"] > a["neg"] else ("偏空" if a["neg"] > a["pos"] else "中性"))
        a["samples"] = a["samples"][:4]
        rows.append(a)
    rows.sort(key=lambda x: (-x["count"], -x["author_count"]))
    # 泛指类（A股大盘/美股泛指）不算「资产」，不进榜——它们几乎天天命中，写进去等于噪声
    broad = [r["name"] for r in rows if r["id"] in BROAD_IDS]
    rows = [r for r in rows if r["id"] not in BROAD_IDS]
    tail = [r["name"] for r in rows if r["count"] < min_count]
    rows = [r for r in rows if r["count"] >= min_count]

    # 每日快照（供明日环比用）
    if notes:
        write_json(os.path.join(SNAP_DIR, "%s.json" % date),
                   {"date": date, "keywords": keywords, "caliber": CALIBER,
                    "by_asset": {r["id"]: {"count": r["count"], "authors": r["author_count"]}
                                 for r in rows},
                    "notes": len(notes), "fetched_at": now_cn().isoformat(timespec="seconds")},
                   indent=None)

    # 昨日对比
    prev = None
    p = os.path.join(SNAP_DIR, "%s.json" % _yesterday(date))
    if os.path.exists(p):
        from common import read_json
        prev = read_json(p)
    prev_map = ((prev or {}).get("by_asset") or {}) if (prev or {}).get("caliber") == CALIBER else {}
    for r in rows:
        old = (prev_map.get(r["id"]) or {}).get("count")
        r["prev_count"] = old
        r["delta"] = (r["count"] - old) if isinstance(old, int) else None

    matched = sum(1 for n in notes)
    log("  ✅ 微博讨论：%d 词 → %d 条 → 资产 %d 个（< %d 条的 %d 个进长尾）· 丢弃 重复%d/广告%d/无归属%d"
        % (len(keywords), matched, len(rows), min_count, len(tail),
           dropped["dup_link"] + dropped["dup_text"], dropped["ad"], dropped["unattributed"]))
    return {
        "ok": bool(rows) or not fail,
        "keywords": len(keywords),
        "dynamic": list(dynamic or []),
        "notes": matched,
        "min_count": min_count,
        "tail": tail[:10],
        "broad_excluded": broad[:6],
        "dropped": dropped,
        "texts": [n["text"][:180] for n in notes],
        "by_asset": rows[:12],
        "per_keyword": per_kw,
        "failures": fail,
        "source": "weibo(keyword)",
        "note": "" if rows else "本期无命中（可能实例异常）",
    }


def _fmt_time(raw):
    if not raw:
        return ""
    try:
        from datetime import datetime, timedelta, timezone
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def _yesterday(date):
    from datetime import date as _d
    from datetime import timedelta
    return (_d.fromisoformat(date) - timedelta(days=1)).isoformat()


def build_breakout(cfg, adict):
    """微博热搜 → 出圈层（与抖音同构，不做热度加权）"""
    res = fetch_hot(cfg)
    if not res["ok"]:
        return {"ok": False, "items": [], "note": "；".join(res["errors"][:1])}
    items = []
    for i, it in enumerate(res["items"], 1):
        word = (it.get("title") or "").strip()
        if not word:
            continue
        m = adict.match(word)
        aids = [x["id"] for x in m["matched"] if adict.is_investable(x["id"])]
        is_fin = any(k in word for k in FIN_WORDS)
        if not aids and not is_fin:
            continue
        items.append({"rank": i, "word": word[:60], "kind": "asset" if aids else "market",
                      "assets": [adict.name_of(a) for a in aids]})
    log("  ✅ 微博热搜：%d 条 → 财经相关 %d 条" % (len(res["items"]), len(items)))
    return {"ok": True, "items": items, "total": len(res["items"]),
            "note": "" if items else "今日热搜无财经条目"}


if __name__ == "__main__":
    from asset_dict import AssetDict
    from common import load_config

    cfg = load_config()
    ad = AssetDict()
    out = build(cfg, ad, limit_keywords=3)
    print("notes", out["notes"], "assets", len(out["by_asset"]))
    for r in out["by_asset"][:5]:
        print("   ", r["name"], r["count"], "条 /", r["author_count"], "作者 /", r["tone"])
    bo = build_breakout(cfg, ad)
    print("热搜", len(bo.get("items") or []))
