# -*- coding: utf-8 -*-
"""
xhs-heat · trade_calendar.py
A股交易日判定（GitHub Actions 门控 + 回溯辅助共用；纯标准库，不装 akshare）

数据：
  scripts/trade_calendar.json —— 来源 akshare 1.21.9 内置 `akshare/data/calendar.json`
  （覆盖 1990-12-19 ~ 2027-12-31，含法定节假日/调休安排）
  超出覆盖范围时尝试拉 akshare 上游最新 calendar.json；仍没有则降级「周一~周五」并打 WARN。

CLI：
  python scripts/trade_calendar.py --date 2027-01-04
  python scripts/trade_calendar.py --github-out [--date ...] [--force]
    非交易日 trade=0（后续业务步骤会被 workflow 的 if 跳过，job 仍绿色）
    force=true 时 trade=1（忽略门控；自动调度不得传）
"""
import argparse
import datetime
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CAL_PATH = os.path.join(HERE, "trade_calendar.json")
UPSTREAM = "https://raw.githubusercontent.com/akfamily/akshare/master/akshare/data/calendar.json"
BJ = datetime.timezone(datetime.timedelta(hours=8))

_CAL = {"loaded": False, "days": set(), "min": "", "max": ""}


def _norm_days(raw):
    out = set()
    for x in raw or []:
        s = str(x).strip()
        if len(s) == 8 and s.isdigit():
            out.add("%s-%s-%s" % (s[:4], s[4:6], s[6:8]))
        elif len(s) == 10 and s[4] == "-" and s[7] == "-":
            out.add(s)
    return out


def _load():
    if _CAL["loaded"]:
        return
    _CAL["loaded"] = True
    try:
        with open(CAL_PATH, encoding="utf-8") as f:
            days = _norm_days(json.load(f))
        _CAL["days"] = days
        if days:
            _CAL["min"], _CAL["max"] = min(days), max(days)
    except Exception as e:  # noqa: BLE001
        print("[trade_calendar][warn] 内置日历读取失败: %s" % e, file=sys.stderr)


def _refresh_upstream(want):
    try:
        req = urllib.request.Request(UPSTREAM, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            days = _norm_days(json.loads(r.read().decode("utf-8")))
        if days:
            _CAL["days"] |= days
            _CAL["min"], _CAL["max"] = min(_CAL["days"]), max(_CAL["days"])
            return want in days
    except Exception as e:  # noqa: BLE001
        print("[trade_calendar][warn] 拉取 akshare 上游日历失败: %s" % e, file=sys.stderr)
    return False


def _norm_date(d):
    if d is None:
        return datetime.datetime.now(BJ).strftime("%Y-%m-%d")
    if isinstance(d, datetime.datetime):
        return (d.astimezone(BJ) if d.tzinfo else d).strftime("%Y-%m-%d")
    if isinstance(d, datetime.date):
        return d.isoformat()
    s = str(d).strip()[:10]
    return s or datetime.datetime.now(BJ).strftime("%Y-%m-%d")


def is_trade_day(d=None, refresh=True):
    """True=交易日；内置日历覆盖内精确，超出范围尝试上游刷新，再不行降级工作日+WARN。"""
    _load()
    s = _norm_date(d)
    days = _CAL["days"]
    if days and _CAL["min"] <= s <= _CAL["max"]:
        return s in days
    if refresh:
        _refresh_upstream(s)
        if _CAL["days"] and _CAL["min"] <= s <= _CAL["max"]:
            return s in _CAL["days"]
    print("[trade_calendar][WARN] %s 超出已知交易日历(%s ~ %s)，降级按周一~周五判定"
          % (s, _CAL["min"] or "?", _CAL["max"] or "?"), file=sys.stderr)
    try:
        y, m, dd = map(int, s.split("-"))
        return datetime.date(y, m, dd).weekday() < 5
    except Exception:  # noqa: BLE001
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="A股交易日判定 / Actions 门控")
    ap.add_argument("--date", default="", help="目标日期 YYYY-MM-DD（留空=北京今天）")
    ap.add_argument("--force", action="store_true", help="忽略门控直接放行（自动调度不得传）")
    ap.add_argument("--github-out", action="store_true", help="把 trade=1/0 与 date 写到 $GITHUB_OUTPUT")
    a = ap.parse_args(argv)
    target = _norm_date(a.date)
    if a.force:
        ok, msg = True, "force=true：忽略交易日门控（目标日 %s）" % target
    else:
        ok = is_trade_day(target)
        msg = ("%s 是交易日：执行" % target) if ok else (
            "%s 非交易日（周末/法定假期）：Actions 跳过（如需强制运行，workflow_dispatch 勾选 force=true 或加 -f force=true）" % target)
    print(msg)
    if a.github_out:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("trade=%d\n" % (1 if ok else 0))
            f.write("date=%s\n" % target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
