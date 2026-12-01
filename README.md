# 资产热度雷达 · xhs-heat

两条腿分开走的资产热度观察：

- **资金侧**：散户真金白银的关注——东财人气榜、同花顺热榜、ETF 成交额与量比
- **出圈层**：全网级信号——抖音热榜财经条目（单独成层，不进热度加权）
- **消息面**：研报与快讯——资产被报道的次数、机构覆盖数
- **社媒侧**：微博关键词搜索（替代已放弃的小红书）

两套口径各有单位，**不做直接换算，也不加总成一个分数**。

线上看板：<https://xhs-heat.hellohopo.dpdns.org>

---

## 一、页面内容（每天 16:10 自动更新）

| 区块 | 指标 | 数据源 |
|---|---|---|
| 概念热度 | 两榜个股的概念标签聚合 + **概念均值涨跌幅** + 映射到资产 | 东财/同花顺 |
| ETF 资金流 | 成交额、涨跌幅、**量比**（与自身近 5 日均值比） | 腾讯行情 |
| 消息面热度 | 资产被报道条数、**机构覆盖数**、财联社加红；**点开看 AI 摘要 + 8 条原文** | 东财研报 + 财联社 + Readhub |
| 微博讨论 | 条数、去重作者数、**词面多空倾向**；点开看 8 条原始微博 | 微博关键词 |
| 出圈 | 抖音 + 微博热搜双源，红徽=资产、蓝徽=市场级 | iesdouyin / 微博 |
| 散户人气榜 | 东财 × 同花顺双列名次、双榜共振、**新进榜/掉榜/名次变化** | 东财/同花顺 |
| 雪球热帖 | 资产级提及（旁证，样本薄），可跳原帖、展开全文 | RSSHub |
| 事件库 | **资产事件**（规则触发 + 人话标题）与**出圈事件**（抖音+微博热搜） | 全部车道 |

## 二、数据来源实测记录

| 结论 | 证据 |
|---|---|
| 东财人气榜只有 Top100 | `pageNo=2` 实测返回 0 只，不支持翻页 |
| 同花顺 `hot_rank_chg` 恒为 0 | 排名变化只能靠自己每日快照跨日算 |
| 东财 `sc` 带 `SZ/SH` 前缀 | 需去前缀转 6 位；北交所 4/8 开头走 `bj` 前缀 |
| 雪球 screener 不可用 | `order_by=tweet/follow7d` 全返回空列表，连续请求触发 `403 Seek IP Blacklisted` |
| 抖音热榜可用且无需登录 | `iesdouyin` 200/50 条；字段 `word/hot_value/label`，名次取数组下标 |
| 腾讯行情成交额在 f[37]（万元） | 与 f[35] 第三段（元）交叉验证一致 |
| 小红书不可行 | 新号当天收到违规预警；461 账号级软封，换 IP/等冷却均无效。代码归档 `scripts/_archive/` |
| 微博关键词可用 | `/weibo/keyword/:kw` 固定 10 条/词、不可分页；15 词命中资产率 78–100%（剔除「基金」公益噪声 10%、「消费」0%） |
| 微博**无互动数** | 路由只给作者+正文+链接+时间，所以社媒侧没有「深度」维度 |
| 财联社分类用英文 slug | `watch`/`fund`/`red`/`hk_us` 才能取到；中文（如「看盘」）返回 **503** |
| RSSHub 实例可用性 | 19 个公共实例实测仅 4 个可用：isrss(1.4s) / slarker(2.0s) / ktachibana(8.6s) / virworks(2.0s)；微博关键词只 isrss 与 ktachibana 支持 |
| urllib 不能取含中文的路由 | `common.http_get` 对 `/weibo/keyword/半导体` 返回 0，改用 `requests`（自动 URL 编码）→ 200 |

## 三、LLM 分工（三档链：Agnes → Gemini → SenseNova）

**只做「批量条目 → 人话」；热度/排名/环比/去重一律规则计算，不交给模型。**

| 任务 | 输入 | 输出 | 频次 |
|---|---|---|---|
| 资产消息摘要 | 该资产当日 8 条报道 | 3 点要点 + 多空倾向 + 一句「最值得盯的」 | Top10 资产 |
| 今日主线 | 概念 Top8 + ETF Top5 + 消息面 Top5 | 一句话（≤55 字） | 1 次 |
| 出圈误判过滤 | 抖音/微博热搜条目 | 是否财经（有资产匹配的永不剔除） | 每批 20 条 |

降级规则（与 portfolio 同）：429 → 该档冷却 60s 并换下一档；401/403/404/410 → 永久跳过；
超时/5xx/解析失败 → 换下一档，**连续 3 次失败本轮跳过 10 分钟**；全失败 → 静默降级为原文列表。
调用间隔 0.9s 防 RPM；结果缓存到 `docs/data/summary/{date}.json`，同日重跑不重复调用。

回归测试：`python scripts/test_llm_chain.py`（8 项，用假后端做确定性降级验证）

## 四、事件库规则（2026-12-01 重建）

旧规则依赖小红书热度序列，XHS 放弃后 `events` 永远为空（实测定位）。新规则用现有车道：

| 规则 | 判据 | 说明 |
|---|---|---|
| 消息面突增 | 条数 ≥8 且 机构 ≥8 且 环比 ≥+50%（无基线时 条数≥15） | 「一堆券商同日写它」 |
| 讨论骤增 | 微博条数 ≥8 且 ≥ 近 7 日均值 2 倍 | 需 7 天基线，12-08 后生效 |
| 加红集中 | 24h 内财联社加红 ≥3 条 | 「突发」 |

事件标题 = 规则事实 + LLM 补一句人话（LLM 失败则只用事实文本）。

## 五、度量层 v3

```
Heat = 100 × (0.45·广度 + 0.35·深度 + 0.20·动量)
广度 = 去重作者数（原来用笔记数，与互动总和共线，45+35 实际是同一信号 80%）
深度 = 单篇互动中位数（原来用互动总和）
动量 = 日历 3 天前对比，截断 [-2,+3]；缺数据就是缺（basis=missing_3d），不靠近邻替代
```

- 历史满 30 天 → 90 日滚动分位数归一（`caliber=rolling`）；不足 → 冷启动截面归一
- **口径切换日标 `trend="rebased"`，不算 delta_heat**（否则全榜跳变被误读成行情）
- 单条贡献上限 10%，迭代收敛（原一步公式实际占比 >10%）

回归测试：`python scripts/test_metrics.py`（11 项，合成历史验证日历对齐/正交化/rebased/断档）

## 六、每天怎么跑

**已定时**：Cloudflare Worker `qdii-dispatch` 的 **16:10** 槽位（含周末）触发 `publish.yml`，
自动走「只跑参考车道」模式（`mode=reference-only, collect=skip`）。

手动触发：

```bash
gh workflow run publish.yml -f mode=reference-only -f collect=skip
```

本地调试：

```bash
python scripts/fetch_heat.py --reference-only   # 参考车道
python scripts/smoke_test.py                    # 配置守门（39 项）
python scripts/test_metrics.py                  # 度量回归（11 项）
python scripts/probe_sources.py                 # 数据源健康探测
```

## 七、定时触发（已接入）

- Worker：`qdii-dispatch`，槽位 **16:10**（错开 douban 16:00 / xiaoxu 16:20 / cmb 16:30）
- 触发参数：`{ mode: "reference-only", collect: "skip" }`
- 手动补跑：`curl "https://qdii-dispatch.homjanon.workers.dev/trigger?repo=xhs-heat&key=<DISPATCH_KEY>"` 期望 204

## 八、存储与清理

每次发布前自动跑 `scripts/retention.py`，只删白名单目录、超期或超量按最旧优先：

| 目录 | 保留 | 用途 |
|---|---|---|
| `docs/data/popularity/` | 90 天 | 人气榜每日快照（新进榜/掉榜/名次变化依赖它） |
| `docs/data/etf/` | 180 天 | ETF 成交额快照（量比依赖它） |
| `docs/data/douyin/` | 180 天 | 出圈事件历史（同时进 `events.json` 的 breakouts） |
| `docs/data/weibo/` | 180 天 | 微博讨论快照（环比依赖） |
| `docs/data/news/` | 180 天 | 消息面条数快照（环比依赖） |
| `docs/data/agg/` | 400 天 | 热度分位基线 |
| `docs/data/reports/` `docs/push/` | 90 天 | 运行报告 / 推送文本 |

## 九、配置驱动（只改 `scripts/sources.json`）

| 段 | 管什么 |
|---|---|
| `lanes.reference.sources` | 车道开关与来源（东财/同花顺/雪球/抖音/ETF） |
| `asset_dict.assets` | 资产词典：36 资产 / 179 别名 |
| `asset_dict.concept_map` | 概念→资产映射（29 条，映射不上只显示数量） |
| `heat` | 热度权重（breadth/depth/momentum）、归一窗口、cap 迭代次数 |
| `storage` | 各目录保留天数与上限 |

改完跑 `python scripts/smoke_test.py`。

## 十、目录

```
scripts/
  sources.json      唯一配置源
  reference_lane.py 资金侧车道：两榜合并/概念聚合/快照/日环比
  douyin_hot.py     抖音热榜 → 出圈事件（进事件库）
  etf_flow.py       ETF 成交额 / 量比
  weibo_hot.py      微博关键词 → 社媒讨论；微博热搜 → 出圈
  news_flow.py      研报 + 快讯 → 资产级消息密度
  rss_util.py       RSSHub 多实例取件（含实例探测）
  heat.py           聚合 / 热度 / 事件库（v3 日历对齐）
  asset_dict.py     词典匹配 + 消歧（内置 13 条自测）
  fetch_heat.py     主流程（含 --reference-only）
  retention.py      存储上限与到期清理
  smoke_test.py     配置守门（44 项）
  test_metrics.py   度量回归（11 项）
  test_llm_chain.py LLM 链降级测试（8 项）
  llm_summary.py    LLM：资产摘要 / 今日主线 / 出圈过滤
  asset_events.py   资产事件（规则 + LLM 标题）
  llm_chain.py      三档降级（XHS 恢复才用得上，保留）
  probe_sources.py  数据源健康探测
  _archive/         小红书采集代码（已放弃，留档）
docs/               看板与产物（Pages 根目录）
.github/workflows/  publish.yml / probe.yml
```

## 十一、合规

- 只采公开榜单数据，无登录、无个人信息、无互动操作
- 全局限速、失败退避、461/403 立即停手
- Cookie 与 API Key 只走 GitHub Secrets / 本地环境变量，绝不入仓

## 十二、实施记录（摘要）

- 2026-11-26：立项，v3 设计落地；A2 实验证明云端可采小红书
- 2026-11-27：小红书账号收到违规预警 → 永久放弃社媒侧；接入东财/同花顺/ETF/抖音四条车道；
  度量层 v3 重写（日历对齐 / 广度深度正交 / 30 天 rebased / cap 迭代）；站点改名「资产热度雷达」；Worker 16:10 接入
- 外部评审逐条核实后采纳；其中「雪球 screener 可用」实测不成立，已否决
