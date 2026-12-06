# T-13 生产配置执行报告

日期：2026-12-06（UTC）。分支：`agent/T-13`。本任务只经管理 API 修改生产配置；仓库仅修改本报告，无应用代码或真实配置入库。

**执行结果：** 四条新工作流已生效。按“验不过跳过”的规则，中文文章最终 11/12 源，英文文章 2/3 源，社区 3/3 源，摄影 6/6 源；另新增 DeepSeek 更新日志。未写入极客公园、OpenAI Cookbook。全部 6 条工作流 RSS 返回 200，四条新流均已出条目。

**备份与权限**

- 修改前完整配置：`/home/ubuntu/rss-pipeline-config-backups/config-20261206T160316167555Z.json`（0600）。
- 修改前密钥存储：`/home/ubuntu/rss-pipeline-config-backups/secrets-20261206T160316167555Z.json`（0600）。
- 上述备份在 16:03:16 UTC 完成；目录权限 0700，内容留在本机，不进入任何 git 仓库。
- 早先 API 脱敏快照：`/home/ubuntu/rss-pipeline-config-backups/config-20261206T155728520260Z.json`（0600）；它不是可独立恢复凭据的完整备份。
- 依据任务澄清答复，例外只读生产容器当前 config/secrets，补全备份并在本机复用现有 RSSHub key。API 配置与实际配置经同一 ETag 核对一致。
- 管理令牌仅在本机从 `.env` 读取；RSSHub URL 按现有 `https://rss.ningzio.com/<路由>` 形式复用现用 key。报告仅列路由，省略查询参数；未输出令牌、key、密钥存储或实际配置全文。

**应用与字段保留验证**

- 先 GET `/admin/api/config` 取得配置和 ETag；基于该快照生成 `{ai, workflows}`，提交前再次 GET 确认版本未变。
- 本地配置验证与 POST `/admin/api/config/validate` 均通过，API 验证返回 HTTP 200、`issues=[]`。
- 16:06:51 UTC，PUT `/admin/api/config` 带读取的 `If-Match`，返回 HTTP 200、`applied=true`、`issues=[]`、`restart_required=false`，无需重启容器。
- 应用后 GET API 并只读实际配置，完整结构逐字段与预期比对一致；`ai`、`x-subscriptions` 整体以及 secrets 存储完全未变。
- `software-updates` 仅在原 OpenAI News 位置移除该源并新增 DeepSeek 更新日志；源集合 diff 恰好 1 删 + 1 增。其余 8 个源的字段与相对顺序、工作流其他字段、动作与参数逐项保持不变。
- 新流所有源均配置指定显示名 `label`，并设置 `source_title_prefix=true`，与原两条流一致。
- 中文动作完整复制 X 流的 `ai_filter`、`ai_summary`，仅替换 filter criteria 为任务给定中文文章口径；provider/model、threshold=0.8、max_input_chars=2200 和其他参数原样复制。
- 英文动作完整复制 X 流的 `ai_filter → ai_summary → ai_translate`，filter criteria 沿用现有内容口径，translate 保留 `mode=bilingual`。社区与摄影 `actions=[]`。

| 新工作流 | 标题 | interval | keep_latest | 最终源数 | 动作 |
| --- | --- | --- | ---: | ---: | --- |
| `articles-zh` | 中文文章 | `30m` | 100 | 11 | ai_filter → ai_summary |
| `articles-en` | 英文文章 | `30m` | 100 | 2 | ai_filter → ai_summary → ai_translate |
| `community` | 社区直通 | `30m` | 50 | 3 | 无 |
| `photography` | 摄影直通 | `60m` | 50 | 6 | 无 |

**写入前验活与最终新增源清单**

25 个候选源均实际抓取，使用生产同款 PublicFetcher（15 秒超时、4 MiB 上限、相同 User-Agent）与 parse_source_feed 验证 HTTP 200 且可解析 RSS/Atom。首轮 20 个通过，5 个异常低并发重试，最终 23 个通过；下表的条目数为验活时上游条目数。原有未变源没有重写。

| 工作流 | 最终 label | 地址或 RSSHub 路由（省略认证参数） | HTTP / 解析 | 上游条目数 |
| --- | --- | --- | --- | ---: |
| `articles-zh` | AIHOT 精选 | `https://aihot.news/feed.xml` | 200 / 通过 | 50 |
| `articles-zh` | InfoQ 中文 | `https://www.infoq.cn/feed` | 200 / 通过 | 20 |
| `articles-zh` | 美团技术团队 | RSSHub `meituan/tech` | 200 / 通过 | 10 |
| `articles-zh` | 逛逛GitHub | `https://wechat2rss.bestblogs.dev/feed/38be32e5376d852c13d3383e4d7a757fd9a55ff6.xml` | 200 / 通过 | 10 |
| `articles-zh` | 阮一峰的网络日志 | `https://www.ruanyifeng.com/blog/atom.xml` | 200 / 通过 | 3 |
| `articles-zh` | Solidot 奇客 | `https://www.solidot.org/index.rss` | 200 / 通过 | 17 |
| `articles-zh` | HelloGithub | RSSHub `hellogithub/home` | 200 / 通过 | 20 |
| `articles-zh` | 小众软件 | `https://feed.appinn.com/` | 200 / 通过 | 10 |
| `articles-zh` | 少数派 | `https://sspai.com/feed` | 200 / 通过 | 10 |
| `articles-zh` | 异次元软件世界 | `https://feed.iplaysoft.com/` | 200 / 通过 | 30 |
| `articles-zh` | 玩樂達人 | RSSHub `playno1/av` | 200 / 通过 | 30 |
| `articles-en` | Anthropic Engineering | RSSHub `anthropic/engineering` | 200 / 通过 | 20 |
| `articles-en` | OpenAI News | `https://openai.com/news/rss.xml` | 200 / 通过 | 1447 |
| `community` | LINUX DO 热门话题 | `https://linuxdorss.longpink.com/top.xml` | 200 / 通过 | 65 |
| `community` | V2EX 最热主题 | RSSHub `v2ex/topics/hot` | 200 / 通过 | 10 |
| `community` | B站每周必看 | RSSHub `bilibili/weekly` | 200 / 通过 | 50 |
| `photography` | BOOOOOOOM | `https://www.booooooom.com/feed/` | 200 / 通过 | 7 |
| `photography` | Feature Shoot | `http://feeds.feedburner.com/FeatureShoot` | 200 / 通过 | 10 |
| `photography` | IGNANT | `https://www.ignant.com/feed/` | 200 / 通过 | 15 |
| `photography` | Bing 每日壁纸 | RSSHub `bing` | 200 / 通过 | 7 |
| `photography` | NASA 每日一图 | `https://www.nasa.gov/feeds/iotd-feed/` | 200 / 通过 | 60 |
| `photography` | Nat Geo 每日照片 | RSSHub `natgeo/dailyphoto` | 200 / 通过 | 10 |
| `software-updates` | DeepSeek 更新日志 | RSSHub `deepseek/changelog` | 200 / 通过 | 23 |

**跳过清单**

| 工作流 | 未写入源 | 地址 / 路由 | 证据与原因 |
| --- | --- | --- | --- |
| `articles-zh` | 极客公园 | `https://www.geekpark.net/rss` | 两次抓取均在 15 秒超时，没有取得可验证 feed。 |
| `articles-en` | OpenAI Cookbook | RSSHub `openai/cookbook` | 首次超时；重试与单独诊断均被生产抓取器以“响应超过 4 MiB”拒绝，无法在生产限制内取得并解析 feed。 |

其他候选源无跳过。已提出后续草稿任务 `T-14` 排查这两个源；本任务未增加替代源、改变 URL 参数或放宽抓取限制。

**两条现有工作流的最终源清单**

- `software-updates`（9 源）：Karakeep、CPA、Folo、RSSHub、Claude Code、Obsidian、Antigravity、DeepSeek 更新日志、Stash。
- `x-subscriptions`（22 源）：OpenAI、Anthropic、Google DeepMind、Hugging Face、Mistral AI、Sam Altman、Varun Mohan、Antigravity、Tibo、Karpathy、Simon Willison、Ethan Mollick、宝玉、歸藏、Mark Gurman、郭明錤、Jane Wong、吴说区块链、ZachXBT、Lookonchain、Magnum Photos、National Geographic。

`software-updates` 移出的原源为 OpenAI News（旧 label 为 OpenAI），该源已通过验证并加入 `articles-en`。`software-updates`、`x-subscriptions` 无因验活失败而删除的原有源。

**生产复验**

复验时间：`2026-12-06T16:08:21.690926+00:00`。GET `/reader/api/feeds` 返回 HTTP 200，完整列出下表 6 条工作流；GET `/healthz` 返回 HTTP 200、`status=ok`。逐条使用 curl 请求本机 feed，全部 exit=0、HTTP 200，并解析 XML 验证标题、TTL 和条目数。

| 工作流 | 本机路径 | HTTP | 条目数 | TTL（分钟） | 发布状态 |
| --- | --- | ---: | ---: | ---: | --- |
| `software-updates` | `/feeds/software-updates.xml` | 200 | 50 | 60 | 已出条目 |
| `x-subscriptions` | `/feeds/x-subscriptions.xml` | 200 | 100 | 5 | 已出条目 |
| `articles-zh` | `/feeds/articles-zh.xml` | 200 | 100 | 30 | 已出条目 |
| `articles-en` | `/feeds/articles-en.xml` | 200 | 100 | 30 | 已出条目 |
| `community` | `/feeds/community.xml` | 200 | 50 | 30 | 已出条目 |
| `photography` | `/feeds/photography.xml` | 200 | 50 | 60 | 已出条目 |

四条新流的首轮运行记录均已结束，`status=ok`，所配置的 22 个源在生产首轮均 HTTP 200，source error 和 action_failed_count 均为 0。新流 RSS 的全部 300 条输出均通过来源标题前缀核查。本次没有“待首个周期”的新流。

首个成功抓取按既有规则直接发布存量条目；上述已出条目证明首轮抓取/发布和配置生效，不代表存量条目执行过 AI 动作。新条目后续按已核对的动作链处理，本任务未改这项行为。

**仓库验证与交付**

- `.venv/bin/pytest -q`：290 passed、1 failed、2 warnings，18.05 秒；唯一失败为任务已注明的 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`（404 vs 200），未追改或规避。
- `.venv/bin/ruff check rss_pipeline tests`：通过。
- `git diff --check`：通过。
- 对待提交报告执行本机凭据匹配检查：管理令牌、现用 RSSHub key、密钥存储值及其 URL 编码均未出现。
- 仓库仅提交 `REPORT.md`；未改应用代码、测试、生产数据文件或真实配置文件，未合并 main。生产配置由上述管理 API 变更完成。

本机证据目录：`/home/ubuntu/rss-pipeline-config-backups/T-13/`（0700）。`probes.json`、`cookbook-diagnostic.json`、`proposal.json`、`apply-result.json`、`verification.json`、`initial-runs.json` 保存脱敏检查结果，`pytest.txt` 保存测试输出；含配置或 feed 内容的本机辅助文件均为 0600，不入库。
