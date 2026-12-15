# -*- coding: utf-8 -*-
"""
xhs-heat · rss_util.py
RSSHub 多实例取件（带「上次可用实例」记忆，减少无效重试）

实测（2026-12-01）：
  hub.slarker.me 会间歇性连接错误；rsshub.isrss.com 根路径偶发 403 但路由正常。
  6 个实例轮换 + 记住上次成功的实例，能把平均耗时压到 1 次尝试。
"""

import html
import re
import sys
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import log  # noqa: E402

# ⚠️ 不要用 common.http_get（urllib）：含中文的路由（/weibo/keyword/半导体）在 urllib 下会失败返回 0，
#    requests 会自动做 URL 编码。2026-12-01 实测：同一 URL，urllib 0 / requests 200。
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"

_LAST_OK = {"instance": None}
# 健康实例表（2026-12-10 新增）：按用途（keyword/general）缓存本次运行探测出的可用实例。
# 背景：isrss 一挂，15 个词 × 全实例轮换超时 = 898s（12-14 运行实测），是 17 分钟的根因。
_HEALTHY = {}
# 429 冷却：base -> 解封时间戳。ktachibana 限流后 Retry-After 常 30–60 分钟，本次运行内别再撞它。
_BAN = {}
# keyword 轮询游标（2026-12-15）：3 台可用实例时每词换下一台，15 词摊成每台 ~5 次，命中即止。
_RR = {"cursor": 0}


def _retry_after_s(raw, default=600):
    """解析 Retry-After（秒数或 HTTP 日期），夹在 15s–2h，解析不了按 default。"""
    if raw:
        try:
            return max(15, min(int(float(raw)), 7200))
        except Exception:
            try:
                from email.utils import parsedate_to_datetime

                dt = parsedate_to_datetime(raw)
                return max(15, min(int(dt.timestamp() - time.time()), 7200))
            except Exception:
                pass
    return default


def refresh_instances(cfg, route, kind, timeout=8):
    """运行开始时先探测一遍实例健康度并按延迟重排，后续 get() 只打健康实例。

    kind: "keyword"（微博关键词，支持面窄）或 "general"（研报/快讯/热搜）。
    同一 kind 只探测一次；探测结果按耗时升序写入 _HEALTHY[kind]。
    """
    if _HEALTHY.get(kind):
        return _HEALTHY[kind]
    res = probe_instances(cfg, route, timeout=timeout)
    ms_of = {b: ms for b, code, n, ms in res}
    healthy = sorted([b for b, code, n, ms in res if code == 200 and n], key=lambda b: ms_of[b])
    _HEALTHY[kind] = healthy
    if healthy:
        _LAST_OK["instance"] = healthy[0]
    for base, code, n, ms in res:
        mark = "✅" if code == 200 and n else "❌"
        log("   %s %-32s %s %2d 条 %5dms" % (mark, base.replace("https://", ""), code, n, ms))
    log("   → 可用实例 %d/%d（%s）" % (len(healthy), len(res), kind))
    return healthy


def _order_for(route, cfg):
    """本次 get 的尝试顺序：健康实例优先（keyword 轮询分摊），429 冷却中的实例排最后。"""
    kind = "keyword" if route.startswith("/weibo/keyword") else "general"
    insts = list(cfg["lanes"]["reference"].get("rsshub_instances") or [])
    now = time.time()
    healthy = [b for b in (_HEALTHY.get(kind) or []) if b in insts]
    fresh = [b for b in healthy if _BAN.get(b, 0) <= now]
    healthy = fresh or healthy
    if kind == "keyword" and len(healthy) > 1:      # 每词换下一台，避免单台被 429
        i = _RR["cursor"] % len(healthy)
        _RR["cursor"] = i + 1
        healthy = healthy[i:] + healthy[:i]
    order = list(healthy)
    rest = [b for b in insts if b not in order]
    last = _LAST_OK.get("instance")
    if last in rest:                       # 上次成功的实例在健康表缺失时也要优先试一次
        rest.remove(last)
        order.append(last)
    rest.sort(key=lambda b: 1 if _BAN.get(b, 0) > now else 0)   # 冷却中的排最后
    return kind, order + rest


def get(route, cfg, timeout=12, with_time=False, max_try=3):
    """按实例列表取一条路由，返回 {ok, instance, items, errors}

    timeout 18→12、max_try 默认 3（2026-12-10）：实例大面积故障时全表轮换×超时
    曾把单次运行拖到 17 分钟；健康表 + 尝试上限把最坏情况压回 3×12s/次。
    2026-12-15：keyword 路由按健康实例轮询；429 按 Retry-After 拉黑该实例（本次运行）。
    """
    kind, insts = _order_for(route, cfg)
    tried = 0

    import requests

    errors = []
    for base in insts:
        if tried >= max_try:
            errors.append("已达尝试上限 %d" % max_try)
            break
        tried += 1
        short = base.split("//")[-1][:20]
        url = base.rstrip("/") + route
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": _UA})
        except Exception as e:
            errors.append("%s → %s" % (short, type(e).__name__))
            continue
        if r.status_code == 429:
            sec = _retry_after_s(r.headers.get("Retry-After"))
            _BAN[base] = time.time() + sec
            errors.append("%s → HTTP 429（冷却 %ds）" % (short, sec))
            continue
        if r.status_code != 200:
            errors.append("%s → HTTP %s" % (short, r.status_code))
            continue
        text = r.text
        if "_waf_" in text[:400] or "<html" in text[:200].lower():
            errors.append("%s → WAF/HTML" % short)
            continue
        items = parse_rss(text, with_time=with_time)
        if not items:
            errors.append("%s → 0 条" % short)
            continue
        _LAST_OK["instance"] = base
        return {"ok": True, "instance": base, "items": items, "errors": errors}

    return {"ok": False, "instance": None, "items": [], "errors": errors}


def _tag(raw, name):
    m = re.search(r"<%s[^>]*>(.*?)</%s>" % (name, name), raw, re.S)
    if not m:
        return ""
    v = m.group(1)
    v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", v.strip())
    return re.sub(r"\s+", " ", v).strip()


def strip_html(s):
    s = re.sub(r"<script.*?</script>", " ", s or "", flags=re.S)
    s = re.sub(r"<br\s*/?>", "\n", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    s = s.replace("&quot;", '"').replace("&#39;", "'")
    return re.sub(r"[ \t]+", " ", s).strip()


def parse_rss(xml_text, with_time=False):
    items = []
    for raw in re.findall(r"<item>(.*?)</item>", xml_text, re.S):
        title = strip_html(_tag(raw, "title"))
        desc = strip_html(_tag(raw, "description"))
        # ⚠️ 必须反转义：财联社的 <link> 里是 `?os=web&amp;sv=8.7.9`，不转义的话
        # 服务器会把整串当成一个参数，打开就是「出错了」页（2026-12-02 实测：2301B 错误页 vs 77KB 正常页）
        link = html.unescape(_tag(raw, "link") or "").strip()
        creator = strip_html(_tag(raw, "dc:creator") or _tag(raw, "author"))
        pub = _tag(raw, "pubDate")
        item = {
            "title": title,
            "text": (desc or title)[:1200],
            "creator": creator,
            "link": link,
        }
        if with_time:
            item["pub"] = pub
        if item["title"] or item["text"]:
            items.append(item)
    return items


def probe_instances(cfg, route="/weibo/search/hot", timeout=12):
    """并发实测全部实例，返回 [(base, 状态, 条数, 耗时ms)]

    并行（2026-12-10）：两次探测串行最坏 ~96s，并行压到 ~12s。每实例各 1 请求，不构成压力。
    """
    import time
    from concurrent.futures import ThreadPoolExecutor

    import requests

    insts = list(cfg["lanes"]["reference"].get("rsshub_instances") or [])

    def one(base):
        t0 = time.time()
        try:
            r = requests.get(base.rstrip("/") + route, timeout=timeout, headers={"User-Agent": _UA})
            if r.status_code == 429:          # 探测到限流就直接记冷却，本次运行不再撞它
                _BAN[base] = time.time() + _retry_after_s(r.headers.get("Retry-After"))
            items = parse_rss(r.text) if r.status_code == 200 else []
            return (base, r.status_code, len(items), int((time.time() - t0) * 1000))
        except Exception:
            return (base, "ERR", 0, int((time.time() - t0) * 1000))

    with ThreadPoolExecutor(max_workers=min(len(insts), 6) or 1) as ex:
        return list(ex.map(one, insts))


if __name__ == "__main__":
    from common import load_config

    cfg = load_config()
    if "--probe" in sys.argv:
        i = sys.argv.index("--probe")
        route = sys.argv[i + 1] if len(sys.argv) > i + 1 else "weibo/search/hot"
        # Git Bash 会把 "/xxx" 当路径转换，这里统一补斜杠
        route = "/" + route.lstrip("/")
        route = route.replace("\\", "/")
        print("探测路由:", route)
        for base, code, n, ms in probe_instances(cfg, route):
            mark = "✅" if code == 200 and n else "❌"
            print("  %s %-34s %s  %2d 条  %5dms" % (mark, base.replace("https://", ""), code, n, ms))
    else:
        for r in ["/weibo/keyword/半导体", "/cls/telegraph/watch", "/readhub/financial_express"]:
            res = get(r, cfg, with_time=True)
            print("%-32s ok=%s %s %d 条" % (r, res["ok"], (res["instance"] or "-").split("//")[-1][:18], len(res["items"])))
            if res["items"]:
                print("     ", res["items"][0]["title"][:50])
