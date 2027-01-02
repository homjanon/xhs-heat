# 资产热度雷达 · xhs-heat

两条腿分开走的资产热度观察：

- **资金侧**：散户真金白银的关注——东财人气榜、同花顺热榜、ETF 成交额与量比
- **出圈层**：全网级信号——抖音热榜财经条目（单独成层，不进热度加权）
- **消息面**：研报与快讯——资产被报道的次数、机构覆盖数
- **社媒侧**：微博关键词搜索（替代已放弃的小红书）

两套口径各有单位，**不做直接换算，也不加总成一个分数**。

线上看板：<https://xhs-heat.hellohopo.dpdns.org>

---

## 一、页面内容（交易日 20:10 自动更新）

| 区块 | 指标 | 数据源 |
|---|---|---|
| 概念热度 | 两榜个股的概念标签聚合 + **概念均值涨跌幅** + 映射到资产 | 东财/同花顺 |
| ETF 资金流 | 成交额、涨跌幅、**量比**（与自身近 5 日均值比） | 腾讯行情 |
| **今日主题** | LLM 从当日标题里挑 ≤6 个**可交易板块/品种**，每个带一句「变化」+ 支撑原文 | 见下「主题层」 |
| 资产明细 | 每条消息只归一个最贴切资产；条数/机构/环比，点开看 AI 摘要 + 原文 | 东财研报 + 财联社 + Readhub |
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
| 微博关键词可用 | `/weibo/keyword/:kw` 固定 10 条/词、不可分页；15 词命中资产率 78–100%（剔除「基金」公益噪声 10%、「消费」0%）；2026-12-09 再删 A股/科创50/创业板（宽基不聚焦），换 创新药/固态电池/白银；2026-12-15 删「红利」（娱乐噪声）、「美股」（泛指白搜），补 券商/英伟达 → 13 核心词 + 2 动态槽 |
| 微博**无互动数** | 路由只给作者+正文+链接+时间，所以社媒侧没有「深度」维度 |
| 财联社分类用英文 slug | `watch`/`fund`/`red`/`hk_us` 才能取到；中文（如「看盘」）返回 **503** |
| RSSHub 实例可用性 | 2026-12-15 实测 24 实例：可用 keyword = woodland.cafe（12/12 稳）、peachyjoy.top（11/12，偶发连接错误）、ktachibana（跑 8–10 次后 429，Retry-After 30–60 分钟，仅兜底）；isrss/slarker/virworks/rssforever/umzzz 不可用；get 按健康实例轮询分摊 + 429 冷却拉黑 |
| urllib 不能取含中文的路由 | `common.http_get` 对 `/weibo/keyword/半导体` 返回 0，改用 `requests`（自动 URL 编码）→ 200 |
| RSS 链接必须反转义 | 财联社 `<link>` 是 `?os=web&amp;sv=8.7.9`，不转义则打开「出错了」（2301B 错误页 vs 77KB 正常页）；`rss_util.parse_rss` 已 `html.unescape` |

## 三、LLM 分工（三档链：Agnes → Gemini → SenseNova）

**只做「批量条目 → 人话」；热度/排名/环比/去重一律规则计算，不交给模型。**

| 任务 | 输入 | 输出 | 频次 |
|---|---|---|---|
| **今日主题** | 当日全部标题（≤110 条，含词典未命中的） | ≤6 个可交易主题 + 一句变化 + 支撑条目 | 1 次（3–4s） |
| 资产消息摘要 | 该资产当日 8 条报道 | 3 点要点 + 多空倾向 + 一句「最值得盯的」 | Top10 资产 |
| 今日主线 | 概念 Top8 + ETF Top5 + 消息面 Top5 | 一句话（≤55 字） | 1 次 |
| 出圈误判过滤 | 抖音/微博热搜条目 | 是否财经（有资产匹配的永不剔除） | 每批 20 条 |

降级规则（与 portfolio 同）：429 → 该档冷却 60s 并换下一档；401/403/404/410 → 永久跳过；
超时/5xx/解析失败 → 换下一档，**连续 3 次失败本轮跳过 10 分钟**；全失败 → 静默降级为原文列表。
调用间隔 0.9s 防 RPM；结果缓存到 `docs/data/summary/{date}.json`，同日重跑不重复调用。

**日志里怎么看用的哪家**（2026-12-02 加）：

```
  LLM 链（逐档降级）：
   ✅ Agnes agnes-3.0-flash    已配置
   ✅ Gemini 3.5 Flash-Lite    已配置
   ✅ SenseNova 6.8-flash-lite 已配置
     🤖 Agnes agnes-3.0-flash   0.9s  今日主题
     🤖 Agnes agnes-3.0-flash   0.7s  事件标题·创业板
  === 本轮 LLM 用量 ===
   Agnes agnes-3.0-flash    成功 8 · 均 0.9s
   Gemini 3.5 Flash-Lite    未调用
   SenseNova 6.8-flash-lite 未调用
```
同时写进 Actions 的 Job Summary（`/tmp/llm_usage.txt`）。

**三档实测**（2026-12-02）：Agnes 0.9s ✅ / Gemini 0.4s ✅ / SenseNova **原 `deepseek-flash` 恒 429**
（`RateLimitExceeded.EndpointRPMExceeded`，换 `deepseek-v4-flash` 报「用户组无可用实例」）→
换同平台 **`sensenova-6.8-flash-lite` + `thinking: disabled`** 后 1.0s ✅。
⚠️ 6.8 系列**必须关思考**：不关的话思维链写进 `content`、max_tokens 被吃光（实测 finish=length、content 为空）。

诊断命令：`python scripts/check_llm.py`（本地）或 `gh workflow run llm-probe.yml`（云端，逐个实测三档）

回归测试：`python scripts/test_llm_chain.py`（8 项，用假后端做确定性降级验证）

## 四、事件库规则（2026-12-01 重建）

旧规则依赖小红书热度序列，XHS 放弃后 `events` 永远为空（实测定位）。新规则用现有车道：

| 规则 | 判据 | 说明 |
|---|---|---|
| 消息面突增 | 条数 ≥6 且 机构 ≥3 且 环比 ≥+50%（无基线时 条数≥6） | 单归属后计数比旧口径小 3–5 倍，阈值同步下调 |
| 讨论骤增 | 微博 ≥8 条 且 ≥ 近 7 日均值 2 倍 | 基线需同口径快照 |
| 讨论活跃 | 微博 ≥10 条，且**基线还没建立** | 不说成「翻倍」，冷启动阶段专用 |
| 重要快讯 | 24h 内财联社标红 ≥2 条 | 标红=财联社编辑的重要程度标记，**不是风险预警** |

泛指类（A股大盘 / 美股泛指）**不参与事件判定**——它们几乎天天命中，写进事件库等于噪声。

事件标题 = 规则事实 + LLM 补一句人话（LLM 失败则只用事实文本）。

## 四之二、消息面/微博 v2：日期窗 · 单归属 · 主题层（2026-12-02）

**问题**：旧实现 `match()` 返回全部命中，一篇宏观研报同时算给 A股大盘/创业板/科创50/存款/债基，
导致榜单永远是那几个词，且计数虚高 2–3 倍；研报列表还会挂 4 天，过期内容一直占榜。

| 改动 | 做法 | 实测效果 |
|---|---|---|
| 日期窗 | 只保留 T-1 与 T（北京时间 00:00 切） | 175 条 → 剔掉 60 条过期 |
| 单归属 | 打分 = (别名长度−1) × 出现次数 × 置信度；标题命中 ×1.6；泛指类 ×0.25；取最高 | 创业板 36→9、科创50 28→6，A股大盘掉出榜 |
| 主题层 | 当日标题一次性喂 LLM 挑 ≤6 个可交易板块 | 产出「算力芯片 / 存储芯片 / PCB / 固态电池」，每条带「变化」 |
| 口径标记 | 快照写 `caliber: single_v2`，口径不同的历史不参与环比/基线 | 避免切换日假暴跌 |

微博侧额外三步：**广告过滤**（厂家推荐/供应商评估/代工…）→ **正文指纹去重**（前 24 字，
同内容多号搬运）→ **单归属**。实测 128 条 → 去重后 113 条 → 16 个资产（<3 条的进长尾）。

⚠️ **主题只用于「当日阅读」，资产用于「跨日可比」**——两者粒度不同，不互相替代，也不做加法。
⚠️ 词典认不出的条目**仍进主题池**（否则「稀土永磁」这类永远补不上），但不进资产榜。

### 单归属 v3（2026-12-16）：研报只认标题 · 快讯正文门槛 · 弱别名

问题：综述型周报/日报/资金跟踪在正文罗列十几个板块，按正文提及次数取最大 → 铜/机器人/半导体被错塞；「有色」映射铜；顺带提 1 次也算整条。

- 研报（kind=report）**一律只认标题命中**（强别名），正文罗列不算
- 快讯/加红：标题有强别名命中 → 只在标题命中资产里选；标题没有 → 须「强别名合计 ≥3 次 且 有强命中的候选资产 ≤2」才归属，否则无归属进主题池
- 弱别名（有色/国产替代/利率/恒生/医药/国防/IDC/老黄/大饼/马斯克）不能单独定归属；**别名表不动**（微博口语仍用，`pick_primary` 不变）
- AI/算力 与 英伟达/CPO 不再互相改判（各有别名独立竞争）
- sample 带 `hit`（命中别名×次数）与围绕命中处截取的片段；口径标 `caliber: single_v3`
- 同日重放 104 条：非泛指归属 57→30；铜 5→2（两条均为铜矿许可）；机器人 15→5、半导体 11→8、英伟达 2→0

### 热迹提示 v4（2026-12-24）：连榜天数 · 名次变化 · 升温降温

- `scripts/hist_flow.py` 读取 `docs/daily/*.json`，构建时给资产榜（消息面/微博）与今日主题写 `hist`；不新增采集与接口
- 资产（两条榜各自口径，不混算）：名次=表内行序；连榜=连续名次≤5 的天数（含今天）；`rank_delta`=昨名次−今名次；`dir`=条数较昨 up/down/flat/new；另带近 9 日条数与 `top5_7`；**概念热度 chips 同规格**（`reference.concepts`，名次=按只数榜内行序、条数=只数）
- 前端概念 chips：改为两行小卡（首行原名+只数+涨幅，次行连榜徽章 / 名次箭头 / 升温降温 / 9 日迷你柱；`.chips .c.concept` 覆盖样式）
- 主题：跨日匹配（同词 3 分 > 词↔alias 2 分 > 包含且短词 ≥3 字 1.5 分；每日一对一贪心）；`streak`=连续上榜天数；`dir`=消息/微博双指标（双升 heating / 双降 cooling / 一升一降 mixed / 平 flat / 新主题 new）
- 统一起点 2026-12-16（消息面 single_v3 + 微博现行词表），回看上限 30 天；天数等于可考窗口时 `streak_capped=true`（页面提示「口径以来每日都在」）
- 前端：资产行下 `.histline` 徽章 + 名次箭头 + 升温降温 + 9 日迷你柱；主题卡标题行加「连N天上榜/今日新主题 + 方向」，meta 补较昨差值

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

**已定时**：Cloudflare Worker `qdii-dispatch` 的 **20:10** 槽位（含周末）触发 `publish.yml`。
工作流 checkout 后先查 A 股交易日历（`scripts/trade_calendar.py`，内置 akshare 日历 1990-12-19~2027-12-31）：
**非交易日自动 skip**（安装依赖/Smoke/抓数/清理/提交全部跳过，job 绿色、不产生提交，页面沿用上一交易日）；
交易日才走「只跑参考车道」模式（`mode=reference-only, collect=skip`）。

手动触发（默认同门控；`force=true` 强制忽略门控）：

```bash
gh workflow run publish.yml -f mode=reference-only -f collect=skip
gh workflow run publish.yml -f mode=reference-only -f collect=skip -f force=true   # 非交易日补跑/测试
```

门控带来的三处日历口径同步：连榜/主题连续按「有快照的交易日」回溯（跳过错过的周末）；环比基准取「上一份快照」而非昨日；
消息面窗口 = max(2, 今天−上一快照日+1)（周一自动变 4 天，周五~周一，避免周末研报快讯被漏）。

本地调试：

```bash
python scripts/fetch_heat.py --reference-only   # 参考车道
python scripts/smoke_test.py                    # 配置守门（39 项）
python scripts/test_metrics.py                  # 度量回归（11 项）
python scripts/probe_sources.py                 # 数据源健康探测
```

## 七、定时触发（已接入）

- Worker：`qdii-dispatch`，槽位 **20:10**（错开 douban 20:00 / 晚报 evening-brief 20:30）
- 触发参数：`{ mode: "reference-only", collect: "skip" }`
  ⚠️ `collect` 已废弃（小红书采集两步已从工作流删除），保留参数只为兼容 Worker 的 dispatch 体，传什么都忽略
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
