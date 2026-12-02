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

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from common import log  # noqa: E402

# ⚠️ 不要用 common.http_get（urllib）：含中文的路由（/weibo/keyword/半导体）在 urllib 下会失败返回 0，
#    requests 会自动做 URL 编码。2026-12-01 实测：同一 URL，urllib 0 / requests 200。
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"

_LAST_OK = {"instance": None}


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


def get(route, cfg, timeout=18, with_time=False):
    """按实例列表取一条路由，返回 {ok, instance, items, errors}"""
    insts = list((cfg["lanes"]["reference"].get("rsshub_instances") or []))
    last = _LAST_OK.get("instance")
    if last in insts:                      # 上次成功的实例优先
        insts.remove(last)
        insts.insert(0, last)

    import requests

    errors = []
    for base in insts:
        url = base.rstrip("/") + route
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": _UA})
        except Exception as e:
            errors.append("%s → %r" % (base.split("//")[-1][:16], str(e)[:40]))
            continue
        if r.status_code != 200:
            errors.append("%s → HTTP %s" % (base.split("//")[-1][:16], r.status_code))
            continue
        text = r.text
        if "_waf_" in text[:400] or "<html" in text[:200].lower():
            errors.append("%s → WAF/HTML" % base.split("//")[-1][:16])
            continue
        items = parse_rss(text, with_time=with_time)
        if not items:
            errors.append("%s → 0 条" % base.split("//")[-1][:16])
            continue
        _LAST_OK["instance"] = base
        return {"ok": True, "instance": base, "items": items, "errors": errors}

    return {"ok": False, "instance": None, "items": [], "errors": errors}


def probe_instances(cfg, route="/weibo/search/hot", timeout=12):
    """逐个实例实测某路由，返回 [(base, 状态, 条数, 耗时ms)]"""
    import time

    import requests

    out = []
    for base in cfg["lanes"]["reference"].get("rsshub_instances") or []:
        url = base.rstrip("/") + route
        t0 = time.time()
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": _UA})
            items = parse_rss(r.text) if r.status_code == 200 else []
            out.append((base, r.status_code, len(items), int((time.time() - t0) * 1000)))
        except Exception as e:
            out.append((base, "ERR", 0, int((time.time() - t0) * 1000)))
    return out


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
