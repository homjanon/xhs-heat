# -*- coding: utf-8 -*-
"""
xhs-heat · hist_flow.py
资产 / 概念「连榜/名次/升温降温」与今日主题「连续上榜/升温降温」的回算（2026-12-24）

数据来源：docs/daily/<date>.json（每天完整 payload，含参考车道两条资产榜与 themes）。
不新增采集、不新增接口；构建时现算并写回 latest.json / daily/<date>.json，往期浏览也能看当时状态。

口径（polo 2026-12-24 定）：
  - 统一从 2026-12-16 起算（消息面 single_v3 + 微博现行词表上线日；更早口径不同，不硬接）
  - 资产名次 = 当日对应表内行序（by_asset 列表顺序，1 起）；前 5 = 名次 ≤5（表内不足 5 个资产时也按表内名次）
  - 连榜 = 从今天往前连续「名次 ≤5」的日历天数（含今天）；今天没进前 5 则 streak=0
  - 名次变化 rank_delta = 昨日名次 − 今日名次（正=上升）；昨日不在表内为 null
  - 升温/降温 = 本表条数 vs 昨日：up/down/flat/new
  - 主题连续 = 跨日主题匹配（同词 3 分 > 词↔对方 alias 2 分 > 互相包含且短词 ≥3 字 1.5 分；每日一对一贪心）
  - 主题升温/降温 = 消息条数、微博提及双指标：同升=heating、同降=cooling、一升一降=mixed、全平=flat、新主题=new
"""

import os
import re
import sys
from datetime import date as _date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import DAILY_DIR, read_json  # noqa: E402

STREAK_SINCE = "2026-12-16"   # 口径统一起点；要前挪必须先确认旧口径可比
LOOKBACK_MAX = 30              # 最多回看日历天数
SPARK_DAYS = 9                 # 迷你柱展示天数（含今天）
TOP_N = 5


def _norm(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


# ---------------------------------------------------------------------------
# 历史日序列
# ---------------------------------------------------------------------------
def _history_refs(date, daily_dir, since, lookback):
    """返回 [(date_str, reference_dict)]，从昨日往前、到 since 为止，最多 lookback 个**有快照的日期**（新→旧）。

    2027-01-02 起启用交易日门控：非交易日不产出 daily，这里遇缺失日期跳过不断链
    （连榜/名次/主题连续都按「连续有快照的交易日」计）。
    """
    out = []
    cur = _date.fromisoformat(date)
    floor = _date.fromisoformat(since)
    while cur > floor and len(out) < int(lookback):
        cur = cur - timedelta(days=1)
        if cur < floor:
            break
        ds = cur.isoformat()
        p = os.path.join(daily_dir or DAILY_DIR, "%s.json" % ds)
        if not os.path.exists(p):
            continue                           # 非交易日/未产出：跳过，不打断连续计数
        payload = read_json(p) or {}
        out.append((ds, payload.get("reference") or {}))
    return out


def _board(ref, kind):
    return list((((ref.get(kind) or {}).get("by_asset")) or []))


def _rank_map(rows):
    """{asset_id: (rank, count)}，rank 为表内行序（1 起）"""
    m = {}
    for i, r in enumerate(rows or [], 1):
        key = r.get("id") or r.get("name")
        if key:
            m[key] = (i, int(r.get("count") or 0))
    return m


# ---------------------------------------------------------------------------
# 资产榜回算
# ---------------------------------------------------------------------------
def _annotate_board(rows, kind, hist_maps, hist_dates, avail_days, reached_since=True):
    today_map = _rank_map(rows)
    maps = hist_maps                     # [昨日, 前日, ...]
    all_maps = [today_map] + maps        # 新→旧
    # 迷你柱：最近 SPARK_DAYS 天（旧→新）；第 0 项是今天
    spark_len = min(SPARK_DAYS, len(all_maps))

    for rank, r in enumerate(rows, 1):
        aid = r.get("id") or r.get("name")
        count = int(r.get("count") or 0)
        prev = maps[0].get(aid) if maps else None
        prev_rank = prev[0] if prev else None
        prev_count = prev[1] if prev else None

        rank_delta = (prev_rank - rank) if prev_rank is not None else None
        prev_top5 = prev_rank is not None and prev_rank <= TOP_N
        in_top5 = rank <= TOP_N
        new_in_top5 = bool(in_top5 and not prev_top5)

        # 连续前 5（含今天）
        streak = 0
        if in_top5:
            streak = 1
            for m in maps:
                rec = m.get(aid)
                if rec and rec[0] <= TOP_N:
                    streak += 1
                else:
                    break
        capped = bool(streak > 0 and streak >= avail_days and reached_since)

        top5_7 = 0
        for m in all_maps[:7]:
            rec = m.get(aid)
            if rec and rec[0] <= TOP_N:
                top5_7 += 1

        if prev_count is None:
            d = "new"
        elif count > prev_count:
            d = "up"
        elif count < prev_count:
            d = "down"
        else:
            d = "flat"

        # 近 9 日条数序列 [[MM-DD, count], ...]（旧→新；缺日记 0；最后一项=今）
        series = []
        for idx in range(spark_len - 1, -1, -1):
            rec = all_maps[idx].get(aid)
            if idx == 0:
                label = "今"
            else:
                label = hist_dates[idx - 1][5:] if idx - 1 < len(hist_dates) else ""
            series.append([label, rec[1] if rec else 0])

        r["hist"] = {
            "rank": rank,
            "prev_rank": prev_rank,
            "rank_delta": rank_delta,
            "prev_top5": prev_top5,
            "new_in_top5": new_in_top5,
            "streak": streak,
            "streak_capped": capped,
            "top5_7": top5_7,
            "prev_count": prev_count,
            "delta": (count - prev_count) if prev_count is not None else None,
            "dir": d,
            "series": series,
        }
    return rows


# ---------------------------------------------------------------------------
# 主题跨日匹配
# ---------------------------------------------------------------------------
def _theme_score(a, b):
    """a=今日主题，b=历史主题；同词 3 / 词↔alias 2 / 包含(短词≥3字) 1.5 / 否则 0"""
    aw, bw = _norm(a.get("word")), _norm(b.get("word"))
    if not aw or not bw:
        return 0
    if aw == bw:
        return 3.0
    aa = {_norm(x) for x in (a.get("alias") or []) if _norm(x)}
    ba = {_norm(x) for x in (b.get("alias") or []) if _norm(x)}
    if bw in aa or aw in ba:
        return 2.0
    if len(aw) >= 3 and len(bw) >= 3 and (aw in bw or bw in aw):
        return 1.5
    return 0.0


def _link_themes(cur, prev):
    """每日一对一贪心匹配；返回 cur 每个主题在 prev 中的下标或 None"""
    pairs = []
    for i, a in enumerate(cur):
        for j, b in enumerate(prev):
            sc = _theme_score(a, b)
            if sc > 0:
                pairs.append((sc, i, j))
    pairs.sort(key=lambda x: (-x[0], x[1], x[2]))
    res = [None] * len(cur)
    used = set()
    for sc, i, j in pairs:
        if res[i] is not None or j in used:
            continue
        res[i] = j
        used.add(j)
    return res


def _dir_theme(dc, dw, has_prev):
    if not has_prev:
        return "new"
    if dc == 0 and dw == 0:
        return "flat"
    if dc >= 0 and dw >= 0:
        return "heating"
    if dc <= 0 and dw <= 0:
        return "cooling"
    return "mixed"


def _annotate_themes(themes, hist_themes, hist_dates, avail_days, since=STREAK_SINCE):
    """hist_themes: [昨日列表, 前日列表, ...]（新→旧）；与 hist_dates 对齐"""
    if not themes:
        return themes
    # 按时间正序拼成一串：最早历史 … 昨日、今天
    day_list = [list(themes)]
    dates = [None]
    for d, lst in zip(hist_dates, hist_themes):
        day_list.append(lst)
        dates.append(d)
    day_list = list(reversed(day_list))        # 最早 → 今天
    dates = list(reversed(dates))
    n = len(day_list)
    parent_of = [None] * n                    # parent_of[k][i] → 前一天下标或 None
    for k in range(1, n):
        parent_of[k] = _link_themes(day_list[k], day_list[k - 1])

    today_idx = n - 1
    for i, t in enumerate(day_list[today_idx]):
        count = int(t.get("count") or 0)
        weibo = int(t.get("weibo") or 0)
        # 回溯链
        chain_idx = [i]                       # 从今天往前的 day_list 下标序列
        k, j = today_idx, i
        while k > 0 and parent_of[k][j] is not None:
            j = parent_of[k][j]
            k -= 1
            chain_idx.append(j)
        streak = len(chain_idx)
        capped = bool(streak >= n and n >= 1 and (dates[0] == since or n == 1))

        prev = None
        if len(chain_idx) >= 2:
            pk = today_idx - 1
            pj = chain_idx[1]
            prev = day_list[pk][pj]
        prev_count = int(prev.get("count") or 0) if prev else None
        prev_weibo = int(prev.get("weibo") or 0) if prev else None
        dc = (count - prev_count) if prev else None
        dw = (weibo - prev_weibo) if prev else None

        # series（旧→新）：链上最近 SPARK_DAYS 天
        series = []
        cmax = min(streak, SPARK_DAYS)
        for step in range(cmax - 1, -1, -1):
            dk = today_idx - step
            dj = chain_idx[step]
            th = day_list[dk][dj]
            if step == 0:
                label = "今"
            else:
                label = dates[dk][5:] if dates[dk] else ""
            series.append([label, int(th.get("count") or 0), int(th.get("weibo") or 0)])

        t["hist"] = {
            "streak": streak,
            "streak_capped": capped,
            "prev_word": prev.get("word") if prev else None,
            "prev_count": prev_count,
            "prev_weibo": prev_weibo,
            "delta_count": dc,
            "delta_weibo": dw,
            "dir": _dir_theme(dc, dw, bool(prev)),
            "series": series,
        }
    return themes


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------
def annotate(ref, date, daily_dir=None, since=STREAK_SINCE, lookback=LOOKBACK_MAX):
    """就地给 ref 的两条资产榜每行 & themes 每个主题加 hist；并写 ref['hist'] 元信息。"""
    ref = ref or {}
    if str(date) < str(since):            # 口径起点之前不硬算（回填旧日期等）
        return ref
    daily_dir = daily_dir or DAILY_DIR
    refs = _history_refs(date, daily_dir, since, lookback)   # [(date, ref)] 新→旧
    hist_dates = [d for d, _ in refs]
    avail_days = 1 + len(refs)                                # 含今天
    # 连榜是否顶到口径起点（用于「口径以来每日都在」提示；被 lookback 截断时不算）
    reached_since = bool((hist_dates and hist_dates[-1] <= str(since)) or
                         (not hist_dates and str(date) <= str(since)))

    for kind in ("news", "weibo"):
        block = ref.get(kind) or {}
        rows = block.get("by_asset")
        if not isinstance(rows, list) or not rows:
            continue
        hist_maps = [_rank_map(_board(r, kind)) for _, r in refs]
        _annotate_board(rows, kind, hist_maps, hist_dates, avail_days, reached_since)

    # 概念热度（2026-12-24 追加）：reference.concepts 按只数排序，规则同资产榜
    concepts = ref.get("concepts")
    if isinstance(concepts, list) and concepts:
        c_maps = [_rank_map(r.get("concepts") or []) for _, r in refs]
        _annotate_board(concepts, "concepts", c_maps, hist_dates, avail_days, reached_since)

    themes = ref.get("themes")
    if isinstance(themes, list) and themes:
        hist_themes = [list((r.get("themes") or [])) for _, r in refs]
        _annotate_themes(themes, hist_themes, hist_dates, avail_days, since=since)

    ref["hist"] = {"since": since, "available_days": avail_days,
                   "lookback_max": int(lookback), "spark_days": SPARK_DAYS,
                   "top_n": TOP_N}
    return ref
