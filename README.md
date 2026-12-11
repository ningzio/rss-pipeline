# RSS 加工管线

把一个或多个 RSS/Atom 源加工为一条 Folo 可订阅的 RSS 2.0。每个 workflow 独立轮询，action 按 YAML 中的顺序执行。所有 workflow 共用 SQLite，状态按 workflow 隔离。

## 部署

```sh
install -m 0644 config.example.yaml config.yaml
install -m 0600 .env.example .env
```

在 `.env` 填入这些值。

| 变量 | 用途 |
| --- | --- |
| `TECH_NEWS_FEED_TOKEN` | 示例 workflow 的随机订阅令牌，建议使用 `openssl rand -hex 32` 生成 |
| `GEMINI_API_KEY` | Google AI Studio 密钥，供 Gemini Decisions API 使用 |
| `CPA_BASE_URL` | 仅首次从 v1 配置升级时使用，迁移为自定义提供商的端点 |
| `CPA_MAIN_API_KEY` | 示例自定义提供商 `cpa-main` 的密钥；也可在管理页填写 |
| `CPA_API_KEY` | 旧配置迁移后仍支持的原密钥引用 |
| `RSS_PIPELINE_ADMIN_TOKEN` | Web UI 管理令牌，与订阅令牌分别生成 |

在 `config.yaml` 选好源，并在 `ai.providers` 设置提供商的端点和模型目录。AI 动作通过 `ai_config: {provider: cpa-main, model: gpt-6.1-sol}` 引用目录中的模型。

阅读页按需总结、全文翻译分别使用固定配置 `ai.reader_defaults.summary` 和
`ai.reader_defaults.translation`，值均为 `{provider, model}`，引用同一提供商注册表中的
对话模型。可通过现有配置 API 或高级 YAML 修改，保存配置或密钥后热更新，无需重启。
这些是全局配置，不建用户默认模型表或选择 UI；客户端请求不能携带 provider/model。
未配置某类模型时返回 `503 ai_model_unconfigured`，密钥缺失则返回
`503 ai_provider_unavailable`。AI 请求必须使用普通阅读账户登录，写请求还需同源 Origin
和匹配的 `X-Reader-Subject`；未登录返回 401。普通账户的配额策略接缝默认放行；
专用 AI 验收账户受独立的持久调用配额限制，见[受控测试登录](docs/reader-test-access.md)。
AI 生成接口会在加载正文或解析在线模型前核验文章已发布且对当前订阅可见；同一账户体系下共享预处理与实时 artifact，先选择请求语言匹配的首个预处理产物，随后匹配实时产物。缓存命中以 `meta`、完整 `delta` 和 `done` SSE 事件即时返回，不触发模型或新增 usage。
缓存未命中时服务捕获固定模型与文章快照，以 `feed_id + guid + kind + 规范化语言` 在单进程内
共享一个实时 producer。总结通过 LiteLLM Chat/Responses 流逐段返回（输入沿用 6000 字符预算）；
全文翻译复用 HTML 分块，逐块验证结构、属性和代码后返回，标题与原始正文不变。
迟到的订阅者从头接收已有片段。单个连接断开不影响其他订阅者；最后一个断开才取消上游，
未完成调用记 `aborted`。费用始终归启动该次生成的登录用户，等待者和缓存命中不另计费。
每次调用仍固定自身的价格快照；成功产物与本次全部调用流水同事务提交后才发送 `done`。
生成失败或中断保留已发生调用的流水，不保存部分 artifact。翻译中已完成的分块记 `completed`，
被取消的当前分块记 `aborted`。上游缺最终 usage 时明确标记估算，缺终止事件时不接受为成功。
流使用 `meta/delta/done/error` 单行 JSON 事件，每 15 秒发注释心跳，整体生成期限为 175 秒；
错误不包含供应商正文。部署必须保持单 uvicorn worker，并在反代关闭 SSE 缓冲与压缩。

AIClients 为每次 LiteLLM 模型调用记录一条 `ai_usage`，覆盖筛选、总结、翻译的每个
分块、提示词优化与 TTS 的每次尝试。供应商计数标记 `provider`，缺失的输入/输出按字符估算，
标记 `estimated` 或 `partial_estimated`；普通输入已扣除包含在上游总数中的缓存读写 token，
缓存明细缺失用 `cache_detail_known=0` 表示。缺少音频输出 token 时不把音频字节当 token，
输出计数暂为 0，质量标记仍明确为估算。流水仅含身份、模型、数值与稳定错误码，不保存原文、
提示词、模型正文或供应商错误内容。

价格从 [Models.dev](https://models.dev) 的 `https://models.dev/api.json` 导入，
单价单位为 USD / 百万 token。无本地活动版本时后台尝试同步，此后每日同步；启动和阅读请求
不等待价格网络请求。HTTP ETag 与原始 payload SHA-256 用于增量检查；新版本先进入 staging，
完整校验后同事务激活并替换旧版本。网络、schema 错误或超过 20% 的既有可计价模型失去价格时，
保留活动版本，失败记录只存稳定错误码。缺少的缓存写入费率保留 NULL。

自定义中转模型需在 `ai.providers[].models[]` 配置明确的 `source_model_id`，例如
`{id: relay-model, source_model_id: openai/gpt-4o}`。值为完整的 Models.dev 提供商/模型 ID，
模型 ID 内可以包含 `/`。只在确认上游身份后配置，不按显示名称猜测。使用官方默认端点的
builtin 提供商可按精确的 `builtin_id/model-id` 查价；替换端点或源提供商 ID 不同时也需 alias。
该字段通过现有 YAML/配置 API 保存并热更新，不需要重新导入价格。

每次调用开始时固定活动价格快照，结束时将版本、来源、币种和四维费率复制到 `ai_usage`，
用 Decimal 计算成本；切价、改 alias 或重启均不回算历史。普通输入与输出需有费率；发生缓存
读写时还需对应费率。缺价保留全部 token，`cost_usd=NULL`，查询显示 `price_status=missing_rate`；
已计价显示 `priced`，明确的零费率才产生零成本。现有四维账本无法表达分层上下文、音频或独立
推理加价，这类源模型保留为缺价，不把基础文本价格套到其他计费维度。

本地运维可手动重试同步，或只读查看近期流水（含缺价状态）。同步失败返回非零退出码。

```sh
python -m rss_pipeline.ai_runtime.pricing --database data/_pipeline.sqlite3 sync
python -m rss_pipeline.ai_runtime.pricing --database data/_pipeline.sqlite3 usage --limit 100
```

工作流调用以 `actor_kind=workflow` 记账；阅读页调用归首个启动生成的登录用户，缓存读取不新建
流水。管理端优化和 TTS 使用真实登录用户，紧急管理凭据及旧音频任务记为 `system`。
音频任务保存发起用户，显式重试改记重试用户；旧库升级前生成权限 `0600` 的
`.pre-audio-usage.bak`。取消写 `aborted`，失败/超时写 `failed`；finalizer 使用独立短事务、
有限次 SQLite busy 重试与 `(request_id, call_index)` 幂等键。持久化失败会传播错误。
后续流式 producer 可复用 `ai_runtime.usage.ModelCall.capture/add_output` 和
`usage_scope`；子任务继承发起者上下文，`insert_usage` 可组合到产物的同一提交事务。

```sh
docker compose up --build -d
docker compose logs -f rss-pipeline
```

容器经宿主机的 `127.0.0.1:8089` 提供服务。把 HTTPS 反向代理上的 `/feeds/` 指向这个端口，再把 `https://rss.example.com/feeds/tech-news-cn.xml?token=你的令牌` 加入 Folo。订阅 URL 相当于访问凭据，反向代理日志也应避免存其查询参数。`/healthz` 可检查进程是否响应。

首次启动会将 YAML 配置导入 `rss-data` 卷内的 `_pipeline.sqlite3`；之后通过管理页修改配置，原 YAML 保留为冷备，修改它或重启都不会覆盖 DB 配置。改 `.env` 后执行 `docker compose up -d --force-recreate`。工作流、来源、AI 提供商和内容共用这个数据库；密钥仍在 `secrets.json` 或环境变量中。在线备份时使用 SQLite 的备份接口，或停容器后备份整个卷。旧版每个 workflow 单独的数据库文件会留在卷中，新版会初始化自己的共享数据库。

如果构建环境经受管代理访问 PyPI，可用 BuildKit 的 `pip_ca` secret 传入该环境的 CA 证书。证书只用于构建时的 pip 请求。

```sh
docker build --secret id=pip_ca,src=/etc/ssl/certs/ca-certificates.crt -t rss-pipeline .
```

## Web UI

在 `.env` 设置独立的 `RSS_PIPELINE_ADMIN_TOKEN`，可用 `openssl rand -hex 32` 生成。首次设置令牌后执行 `docker compose up -d --build`。通过 HTTPS 打开 `/reader`，桌面 rail 底部或手机右上齿轮进入设置。输入一次令牌换取 30 天绝对有效的 HttpOnly / Secure / SameSite 登录 cookie；阅读和公开 RSS 不需要登录。到期后进入设置才要求重新输入，不中断阅读。连续输错会限速并按 `Retry-After` 提示重试。反向代理须保留 `--proxy-headers`；cookie 写请求校验同源 Origin。脚本客户端可继续使用 Bearer 管理令牌。

设置采用三个竖排分类，手机先进入全屏设置目录。

- **订阅**粘贴 RSS/Atom 地址、自动读取可改标题、选择文章/社媒/图片/视频/通知/播客。直订使用单源零动作聚合，立即首次抓取，再由本站输出标准 RSS；列表支持编辑、暂停/恢复、复制本站地址和删除。准备中等待首次成功抓取；暂停保留已有内容；聚合删除后关联订阅保留为失效。删除聚合产出的订阅不删除聚合。暂停聚合产出的订阅只暂停阅读侧更新，聚合页启停控制公开输出的生产。
- **聚合**保留多源、间隔、保留条数、动作链、公开输出、完整运行记录与高级 YAML。每条聚合指定一个 view，保存同步其订阅；已发布 ID 和 `/feeds/<id>.xml` 保持稳定。来源与动作弹窗先改草稿，保存聚合后生效。来源全文支持自动/开/关；自动比较 RSS 与原文样本，无法判断时不伪造成功，仍须在链中显式添加 `full_text`。运行记录独立成页，返回配置保留草稿与滚动。
- **密钥**管理 LiteLLM 提供商注册表和模型目录。内置及自定义提供商、四类协议、模型拉取/手动添加、引用保护沿用现有能力。密钥只写不读，空白表示不变，保存后输入清空。

旧 `/admin` 暂以 302 跳转 `/reader/settings/aggregations`，`?workflow=<id>` 可映射详情；原管理 API 继续受认证保护。设置的校验、保存、模型获取、规则优化与密钥接口均拒绝匿名写入。配置保存保留 ETag / If-Match（兼容弱 ETag），冲突须重读后处理。

## 播客与文章朗读

每个订阅仍只有一个主分类。第六个「播客」视图同时聚合原声 enclosure 和按需生成的 AI 朗读：混合文章源带音频的条目可出现在播客中，原文章位置与已读键不变。纯播客来源没有音频的公告保留节目说明，不计入未听完数量。原声不经过 TTS，播放不写文章已读；打开节目说明或原文才按原阅读逻辑标读。

文章列表与阅读层右下角的耳机按钮生成当前正文的朗读，不混读摘要/翻译 artifacts。代码块和复杂表格会先要求确认略过。生成使用已保存的 AI 提供商与服务端密钥，通过 LiteLLM `aspeech` 调用 CPA 的 OpenAI 兼容 `/audio/speech`；将 `gemini-3.8-flash-tts` 加入该提供商模型目录即可。多个提供商都有此模型时，可用 `RSS_PIPELINE_TTS_PROVIDER` 指定注册 ID，或用 `RSS_PIPELINE_TTS_MODEL` 指定其他已注册模型。默认固定 Kore 音色；站内 0.75–2× 倍速只调整播放，不重复生成。自定义端点须实际支持 speech、WAV 输出和该 voice；真实音质与 CPA 用量需用 staging keys 验听核实。

用户体系落地前，付费生成、实例听单、队列/进度同步和私有订阅管理以现有管理会话为门槛，校验集中在 `require_audio_write`，没有另造阅读用户身份。匿名可公开浏览和播放原声/已生成音频，本机保存播放进度和队列；匿名请求生成一律拒绝。登录后仍需主动再点一次“听”。带订阅 token 的工作流不会因此变成匿名音频入口。

原声与朗读共用单个全局播放器；切栏目、关闭阅读层不会重建 audio 元素。队列可去重、上移和移除，默认听完自动下一条；未就绪占位会跳过且保留在听单。刷新只恢复位置，不自动播放。播放网络错误保留位置并提供重试。锁屏/后台采用浏览器 Media Session 能力，驾驶前可通过播客 App 下载；网页不承诺离线保活。

音频存于持久卷 `audio/<opaque-id>/`，分段 PCM、校验和与正文快照独立保存，绝不改写文章正文。实例串行生成，分段失败只重试该段；成功段保留 24 小时。重启中断的付费调用标记待重试，不自动重放。最终统一为 24kHz、mono、64kbps MP3，并经 ffprobe 校验后原子发布；Docker 镜像包含 ffmpeg/ffprobe。3000 中文字按 10–15 分钟规划，MP3 约 4.8–7.2MB；批准设计的 2026 年公开参考预算约 $0.18/篇（12 分钟、含 10% 预留），仅供规划，非 CPA 账单报价。原声不产生 TTS 费用。

默认 10GiB 提示容量、12GiB 停止新生成，原声分发快照单文件上限 256MiB，边下载边限制。可通过 `RSS_PIPELINE_AUDIO_SOFT_BYTES`、`RSS_PIPELINE_AUDIO_HARD_BYTES`、`RSS_PIPELINE_NATIVE_AUDIO_MAX_BYTES` 按字节调整，须满足软限不高于硬限。未访问且未被固定、播放队列或现行私有 feed 引用的文件 30 天后可清理；已失效朗读需用户显式重试，GET 永不再生成。私有 RSS 发布最近 90 天 / 100 集；移出后的已发布文件保留至少 7 天供旧 XML 下载，撤销 token 的权限立即失效。备份时同时保存 SQLite 和 `audio/` 引用资产。

在播客筛选区打开「私有订阅」，创建链接后在支持通过 URL 添加节目的播客 App 中粘贴。只包含听单中已就绪的朗读和已缓存原声，原声只在主动加入听单且启用 feed 后准备快照；不会下载整源。Feed 与下载链接使用独立 256-bit 随机 path token，数据库仅保存哈希，完整链接只在创建/更换当次显示。更换和停用立即撤销旧 feed、HEAD、Range 下载权限，已下载到 App 的文件无法远程删除。外部 App 的进度独立于本站。

反向代理需将 `/podcast/` 交给同一应用，保留可信 HTTPS origin；此路径绕过共享缓存与交互式挑战，并将访问日志中的 token 段脱敏。不要把私有订阅 URL 放入公开 RSS、文章分享或服务工作者缓存。上游 enclosure/封面地址不在公开音频 API 中返回；只有明确设置来源 `media_public: true` 时，工作流 RSS 才输出原声 enclosure/iTunes 元数据。旧 GUID 的媒体补录仅更新独立字段，不重跑动作、不重发历史；升级迁移会先写权限 0600 的备份。

订阅、聚合 view 与提供商共享 T-69 的 ConfigDB 配置服务及 revision/ETag。已有 DB 首次升级前自动保存 `0600` 的 `*.pre-reader-config.bak`（含已提交 WAL），在事务内补充 view、来源全文模式和关联订阅；重复加载不重复升级或复活已删订阅。已导入 DB 的部署不会重读 YAML；显式 file-backend 回滚路径仍保留 `.<hash>.reader.bak`。已知六条聚合保留原 ID 与 URL；软件更新中的博客拆分由 Wally 部署时依据真实配置执行，本程序不会猜测地址、搬移或删除历史。软件更新拆分时保留原博客来源元数据并停用抓取，在新聚合中启用相同来源，维持旧条目标题及来源输出。配置保存后热应用，生产迁移与部署不由本任务自动执行。

新建 AI 筛选动作会预填通用中文规则，可编辑或「恢复默认」；「AI 优化」使用已保存的对话模型整理原意与结构，预览后点击「采用」写入草稿，再保存配置生效（专用决策模型不参与优化）。接口 `POST /admin/api/ai/optimize-prompt` 接受 `{provider, model, text}`，返回 `{text}`，需要管理令牌，失败或超时返回明确错误。

可从 AI 配置页填写或替换密钥，密码框只写不回显，留空不修改。密钥通过 `/admin/api/secrets` 写入持久卷的 `secrets.json`，文件权限为 `0600`；配置文件只存连接信息和模型目录。密钥名由提供商 ID 大写并把 `-` 换成 `_` 后加 `_API_KEY`，例如 `cpa-main` 对应 `CPA_MAIN_API_KEY`。运行时依次检查派生名、迁移保留的原引用名、内置目录环境变量名；每个名字先读密钥库，再读环境变量。绿点表示存在可用密钥，红点表示未配置。保存表单时先暂存提供商密钥，配置保存成功后一起热应用，避免新动作先于密钥生效。从管理页保存配置或密钥后立即热应用，无需重启容器；未变更的工作流继续运行并保留缓存输出。热应用失败时保留旧活动配置，页面提示重启后生效，保存响应包含 `applied: false` 和 `apply_error`。

### 配置存储、导出与回退

默认配置后端为 SQLite。首次启动配置表为空时，优先导入 `RSS_PIPELINE_EDITABLE_CONFIG` 指定的现有文件，否则读取 `RSS_PIPELINE_CONFIG`（默认 `config.yaml`）。导入前在可写的数据目录保存原始 YAML 的 `config.yaml.<摘要>.pre-config-db.bak`（0600），首次增加配置表前通过 SQLite backup API 保存 `_pipeline.sqlite3.pre-config-db.bak`（0600，包含已提交 WAL）。原 YAML 不改写；配置行与初始化版本在一个事务内提交，失败不留下部分配置，后续启动可重试。初始化后的数据库成为配置事实源，即使原 YAML 缺失或变化也不重导。

配置表为 `config_workflows`、`config_sources`、`config_ai_providers`，`config_state` 保存全局版本。来源的 `view` 保留五种视图，`full_text: true/false` 分别存为 `on/off`；表结构预留 `auto`，当前版本不启用此模式。工作流和来源支持 `enabled`（默认 `true`）；停用工作流撤销轮询和 feed，停用来源停止后续抓取，保留缓存。每轮轮询先检查 DB 版本，另每秒检查一次以发现新增、启用的工作流；无需文件监听。保存使用 SQLite 写事务和版本校验，未改变的配置保持版本，过期版本仍返回 412；入口继续归一化 Cloudflare 的 `W/` 弱 ETag。

管理页「高级」及 `GET /admin/api/config/yaml` 保持现有脱敏编辑语义。完整备份/排障使用离线可用的导出命令（只读 DB，不启动 worker、不执行迁移），输出原子写入权限 0600 的 YAML，保留源地址和密钥引用名：

```sh
python -m rss_pipeline.export_config \
  --database /app/data/_pipeline.sqlite3 \
  --output /app/data/config-export.yaml
```

迁移失败可停止 worker，设置 `RSS_PIPELINE_CONFIG_BACKEND=file` 后使用原 YAML 回到文件模式；该模式保留原有管理接口和热应用。若需要回退已修改的 DB 配置，先导出，再将 `RSS_PIPELINE_CONFIG` 和 `RSS_PIPELINE_EDITABLE_CONFIG` 都指向导出副本。默认值 `db` 恢复数据库模式；文件模式期间的修改不会自动覆盖已经初始化的 DB。数据库不可读时默认启动失败，不自动使用可能过期的冷备。

### 旧 AI 配置迁移

首次导入时，旧 `ai.configs` 在内存中转换为 `ai.providers` 后写入 DB：`openai-compatible` 转为 `custom` + `openai-chat`，旧 `model` 进入单条模型目录；`gemini-decisions` 转为内置 Google，模型为 `gemini-decision-1`。动作改为引用 `{provider, model}`，筛选规则和阈值不变，原字段删除。

更早的 v1 配置也直接导入提供商结构，原文件及其 `.pre-config-db.bak` 保持原始字节。迁移用 `legacy_api_key_env` 保留旧密钥引用作为回退，不复制密钥明文到配置；特殊旧 ID 会规范化，并用 `legacy_id` 保留队列查找所需的原 ID。已有 SQLite 队列中的旧引用和 v1 模型参数继续解析。重复启动不会再次迁移或生成多份备份。显式文件模式沿用旧的 `.ai-configs.bak` / `.v1.bak` 备份后改写文件的迁移方式。

模型目录接口为 `POST /admin/api/ai/models`，需要管理令牌。可提交 `{provider_id: "google"}`，或提供商草稿字段 `source/builtin_id/api_base/protocol` 和可选 `api_key`。本次传入的密钥仅用于拉取，不落盘。接口返回 `[{id, name}]`，支持 OpenAI 兼容、Gemini、Anthropic 目录和分页；15 秒超时或远端错误会返回明确提示。Bedrock 目录暂不自动拉取，可手动添加模型。内置目录没有硬编码默认模型，因此不显示「恢复默认模型」。

## 处理方式

- 源轮询与订阅地址检查（`/reader/api/settings/inspect`）共用固定 16 MiB（16,777,216 字节）的 feed 响应体上限，按解压后的流式数据计数，不依赖 `Content-Length`。超过上限立即中止，不解析或写入部分条目；轮询记录失败，地址检查返回读取失败。公网地址/DNS 校验、最多 3 次重定向、15 秒抓取超时及最多 6 个并发抓取继续生效；全文页面仍限 2 MiB。
- 每个源第一次成功读取时，现有条目以原始内容发布。之后的新条目才经过 action。手动调整 action 的参数会应用于之后入队的条目。
- 输出条目只要有已知来源，就带 RSS 2.0 `<source url="源 feed 地址">显示名</source>`；来源可配置可选的 `label`（管理页「显示名」），显示名依次取 `label`、最近抓取到的 feed 标题、来源 `id`（未设置时用自动生成的 key）。工作流 `source_title_prefix: true`（「RSS 输出 → 标题标注来源」，默认 `false`）还会把标题显示为 `[显示名] 原标题`。这两项在输出时生效，保存后无需重新处理已有条目，AI 仍看到未加前缀的标题。源标题随正常抓取缓存，不额外请求；旧数据库自动备份为权限 `0600` 的 `.pre-source-labels.bak` 后迁移，历史条目在正常重抓命中原 GUID 时补齐来源，无法确定来源的条目暂不标注。
- `ai_filter` 经 LiteLLM 的进程内 Decisions SDK 调用决策模型（包括 `gemini/gemini-decision-1`），不使用普通对话模拟判定。它按标题、来源和正文片段判断是否应该跳过。达到阈值才丢弃，调用失败时继续处理。SQLite 的 `action_runs` 保存判定分数、规则哈希和实际结果。
- 来源的 `full_text` 使用字符串模式：`auto`（新源默认）、`on`（人工开启）、`off`（人工关闭）。仅含 `full_text` 动作的工作流会采样抓取：首次运行及每 7 天取最近最多 3 条，对比 feed 与提取正文的去标签纯文本长度；比例中位数达到 85% 则自动关闭，否则自动开启。无有效样本时保留上次结论（首次保持关闭），1 小时后重试；人工模式不采样。管理页和运行记录显示结论、比例、样本数及时间。首次成功抓取仍原样发布历史条目，后续新条目才执行动作。
- 比较使用归一化纯文本：忽略与条目标题完全相同的独立标题块及独立 URL 引用行，避免「正文相同、页面仅多出来源网址」误判为摘要；普通内文网址仍计数，引用链接仍保留在正文 HTML。状态同时记录原始和归一化长度，供核查。
- 旧配置加载时会先备份（0600）再幂等迁移：`full_text: true` → `auto`，`false` 或省略 `full_text` → `off`（保留旧默认关闭语义）；新源默认仍为 `auto`。`on/off` 始终覆盖自动结论。提取向 precision 倾斜并清除元信息、分享及栏目家具；正文不足 100 字符、不比 feed 长或超过 `max(1000, feed纯文本长度) × 12` 时保留 feed，并在动作 metadata 记录原因。1000 字符基数允许标题型摘要取得常见长文，12 倍上限拦截极端膨胀。
- `ai_summary` 经 LiteLLM `acompletion` 生成纯文本摘要，追加到独立的 `artifacts` 通道（`kind=summary, position=lead, format=text`），不改正文；选择 OpenAI Responses 协议时使用 `aresponses` 提取文本。短正文仅要求一句摘要，纯署名、链接等非正文元数据不生成摘要；与正文完全相同的摘要也不重复追加。模型调用失败时沿用该动作之前的内容。
- `ai_translate` 翻译动作链当前位置的正文（正文为空时使用源条目摘要），通过与 `ai_summary` 相同的 LiteLLM 通路调用提供商。`ai_config: {provider, model}` 引用提供商目录；`params.target_language` 为目标语言，默认 `简体中文`。`params.mode` 保留 `replace`（默认）和 `bilingual` 以兼容旧配置，两者均只追加 `kind=translation, position=lead, format=html` 的 artifact，不改变标题、正文或源摘要，也不控制正文呈现。HTML 结构、链接、图片与代码保持，代码不译；专有名词与技术术语要求一致。即使源语言与目标语言相同也照常调用，不做语言检测。
- 动作默认只读取当前正文，源条目摘要仅作正文为空时的回退。`ai_filter` 的摘录有意排除 artifacts；摘要和翻译输入也不包含先前的附加产物。RSS `description` 使用源摘要的纯文本（为空时回退正文），`content:encoded` 保留正文 HTML；音频文章接口同样不拼入 artifacts。摘要和翻译仅生成、保存，供登录后的 AI 接口按需取用。无法确认原文边界的单个旧 inline 摘要块保持存储现值；可确认的早期双语重复摘要按下述规则迁移。
- 翻译顺序有意义：`full_text → ai_translate` 翻译提取后的全文；两种 mode 后接 `ai_summary` 均对该步的原正文生成摘要；`ai_summary → ai_translate` 不会再翻译摘要。长文优先沿块级元素边界分块，每次输入不超过 4000 字符；过大的单块继续按子元素及文本的句子/空白边界切分，无可用边界时保留所有字符逐段处理。逐块完成后按原结构拼回，不截断尾部。任一块超时、失败、返回不完整内容或改变 HTML/代码结构时，整个翻译动作记为 `failed`，条目保持该动作之前的内容并继续后续动作。每次提供商调用保留 60 秒超时，整个翻译动作允许跨多个分块执行；成功结果与 artifacts 一起由 SQLite 检查点缓存，重轮询或重启不重复翻译、也不重复追加产物。翻译运行记录 metadata 包含 `provider`、`model`、`target_language`、`mode` 与 `body_rewritten=false`；总结记录 `lang` 与 `max_input_chars`。
- `keep_latest` 只限制 RSS 输出条数，已见 GUID 和处理结果保留在 SQLite 中；运行记录与关联动作明细按工作流滚动保留最近 200 轮，历史无 run id 的动作记录另保留最近 200 条。AI 请求若在结果落盘前中断，恢复时跳过该次调用并继续处理。
- 针对私人订阅，服务端只把标题、来源名和文章片段发给判断模型。确认源内容适合发送给你启用的模型服务后再开启 AI action。

LiteLLM 在首次模型调用时懒加载，依赖下限为 `1.111.0`。Decisions 的请求和概率格式参考 [LiteLLM 官方文档](https://docs.litellm.ai/docs/decisions)。

Action 模块放在 `rss_pipeline/actions/`，导出一个声明名称、参数 schema、运行函数和 `requires` 能力类型的 `ACTION` 即可注册。无 AI 依赖的动作可以省略 `requires`。

改写型动作只更新当前 `content`；附加产物通过 `ActionResult.artifacts: list[ArtifactOutput]` 追加，`body` 只含数据，不拼接标题或分隔线。runner 为每份产物记录 `action` 和从 0 开始的 `action_index`，同一动作出现多次也保留多份。默认传给动作的 `item.artifacts` 为空；消费已有产物须在 `Action` 上显式声明 `consumes_artifacts=("summary", ...)`，只会收到这些 kind。完整通道由 runner 保留，不因动作返回的 item 而丢失。产物同时写入条目检查点和 `action_runs.artifacts`，运行明细 API 返回各动作的产物列表。旧库自动备份为权限 `0600` 的 `.pre-artifacts.bak` 后增加审计字段，旧条目及旧运行记录默认空列表，重复启动不再迁移。

成功动作的 summary/translation 还在同一事务中写入 `entry_ai_artifacts`：使用 workflow ID + GUID、kind、步骤、规范化语言与参数/提示版本标识产物，记录 provider/model 来源；不按用户分片。写入失败时正文检查点、动作审计和统一产物一并回滚。失败或中断动作保留审计，不提交部分产物。历史 `replace` 已覆写而没有原文快照的条目保留 `entries.ai_legacy_replace=1` 例外标记和现存正文，不回抓、不制造原文或给正文添加「原文」标签；新的兼容 `replace` 不会设置该标记。

启动初始化 SQLite 时，存量条目（包括待处理检查点）和动作记录中 `kind=translation, position=trail` 的产物自动迁移为 `lead`。修改前使用 SQLite backup API（包含已提交 WAL）备份为 `<数据库名>.pre-translation-lead.bak`，权限 `0600`，已有备份不覆盖；条目与动作记录在同一事务内更新。仅修改匹配产物的 position，数组顺序、正文、其他 kind 和队列状态保持不变。无匹配产物时不改写记录、不创建备份，重复启动无副作用；存量条目随后通过统一渲染层展示标签和新顺序，不调用 AI。

早期版本曾将摘要拼入正文，再将整块内容以双语模式翻译，造成摘要重复且译文没有标签。启动时仅对已发布、没有 artifacts、具有成功且相邻的 `ai_summary → ai_translate(bilingual)` 动作记录、且符合旧版双摘要 HTML 包装的条目恢复独立通道：保留原正文，将首份摘要和全文译文恢复为 lead artifacts，并同步对应动作的 artifacts 审计。迁移前使用 SQLite backup API 写入权限 `0600` 的 `*.pre-inline-artifacts.bak`，条目和审计在同一事务中更新，重复启动不重写。缺少动作证据、待处理条目、单摘要和现代 artifacts 不变；不调用 AI。

GitHub 发布日志中的临时签名截图地址会恢复为对应的 `github.com/user-attachments/assets/<UUID>` 永久链接，避免缓存后因签名过期裂图。存量正文、HTML artifacts 及动作产物审计在启动时自动修复，先写权限 `0600` 的 `*.pre-github-images.bak`，重复启动不重写；代码示例和文本中的 URL 不改写。缺少历史 `source_key` 的 GitHub release / X 条目，只在原文仓库或用户与当前唯一配置的 release feed / RSSHub 用户源精确匹配时恢复输出来源标签，不改存储或执行动作。

RSS/Atom 的图片 enclosure 会补入正文并与已有图片按 URL 去重；音视频 enclosure 保留 URL、MIME 与字节长度，继续输出标准 enclosure。条目级 `video` 描述符统一为 `{kind: embed|file, provider, src, poster}`：YouTube 的 watch/youtu.be 地址与 B 站官方播放器经 `video_embeds.py` 的解析表归一化，MP4/WebM enclosure、正文视频直链（包括 video.twimg.com）走 file 通道。输出通过 Media RSS 的 player/content/thumbnail 传递，兼容旧 `embed_url`；所有正文 iframe 仍剥离，只有归一化的白名单播放器进入阅读层。

文章、社媒和视频视图共用 `reader-video.js`，支持封面回退、重试、原文链接和全屏；原生视频只预载元数据，点击才播放。m3u8 不播放，保留封面和原文入口。视频订阅的无视频条目归入文章视图，视频列表只展示带描述符的条目。普通重轮询只补齐缺失的媒体元数据，不覆盖处理后正文、不重新发布、不重跑动作；旧正文含视频或旧 `embed_url` 的记录读取时即可恢复描述符。阅读站对超过 80 字符的查询参数缩短 URL 显示文字，点击目标、链接复制地址与 RSS 正文仍保留完整 URL。

翻译动作配置示例（放在工作流的 `actions` 中，提供商及模型须已注册）：

```yaml
- type: ai_translate
  ai_config: {provider: cpa-main, model: gpt-6.1-sol}
  params:
    target_language: 简体中文
    mode: bilingual
```

## 发布时间修正与存量回填

所有源的新条目在入库时都会检查发布时间：晚于本次抓取时刻 **5 分钟以上**的，钳到抓取时刻；恰好晚 5 分钟的仍在容差内。修正后的时间同时用于条目与排序，首次抓取和待处理队列遵循同一规则。缺失发布时间的条目保持缺失，按抓取时刻排序。

确认上游误标后，可在来源配置中添加 `pubdate_offset_hours`（默认 `0`，允许 `-24` 到 `24`，支持小数小时），通过管理 API 或「高级」YAML 保存热应用。先将 RSS/Atom 日期解析成 UTC，再加偏移，最后在入库时检查未来时间。例如，InfoQ 中文把北京时间标为 GMT，可配置为：

```yaml
sources:
  - id: infoq-zh
    url: https://www.infoq.cn/feed
    pubdate_offset_hours: -8
```

修改偏移仅影响新条目；普通重抓不覆盖已发布内容。管线保留上游原始发布时间、已应用的偏移与抓取时刻，便于安全重算。旧数据库自动备份为权限 `0600` 的 `*.pre-publication-times.bak` 后补充这些字段，不自动猜测历史来源或偏移。输出 RSS 的 `<source url>` 保留来源的 scheme、host、path，整体移除查询参数；抓取仍使用完整配置地址。

存量使用离线命令回填。先保存确认过的源偏移，再**停止 worker**（避免进行中的动作把旧条目快照写回），使用同一版本代码和生效配置预览：

```sh
python -m rss_pipeline.export_config \
  --database /app/data/_pipeline.sqlite3 \
  --output /app/data/config-export.yaml
python -m rss_pipeline.backfill_dates \
  --database /app/data/_pipeline.sqlite3 \
  --config /app/data/config-export.yaml \
  --workflow articles-zh --source infoq-zh
```

核对统计后加 `--apply` 执行，再启动 worker。`--source` 使用生效配置中的实际 `source.key`（有 `id` 时等于 `id`，否则是 URL 的 SHA-256），并且必须同时指定 `--workflow`。省略这两个筛选参数会处理配置中的全部工作流；没有配置可匹配的存量来源会保留上次偏移，只做未来时间钳制，并计入 `unconfigured_source`。不要按来源名称猜测偏移。

预览只读、不迁移数据库；执行在写锁内先用 SQLite backup API（含已提交 WAL）创建权限 `0600` 的 `*.pre-publication-backfill.<唯一标识>.bak`，再在一个事务中同步修改条目时间、排序及时间依据。失败则回滚；不改正文、artifacts、处理状态或动作记录，不调用 AI。重复执行从原始时间重算，不累加偏移；无变更时不写记录、不生成新备份。每次真正修改都保留独立备份。

旧记录未保存历史抓取时刻，首次回填使用本次执行时间作为钳制上限，并在 `legacy_fetch_fallback` 中计数；不能据此还原过去的真实抓取时刻。原始发布时间与本次上限随后保留，重复回填不会漂移。先抽查预览中的三条时间变化与 `unconfigured_source`，确认范围和数据后再执行。回填命令不会修改配置文件。

## 本地开发

```sh
uv sync
uv run pytest
uv run ruff check .
```

本地启动前，把部署所用的变量导入 shell，或用已安装 dotenv 支持的启动方式。Uvicorn 运行一个 worker，由一个哈希时间轮统一调度所有 workflow（1 秒 tick、512 槽，长间隔使用剩余轮数）。启动及新增/替换工作流立即运行；之后按计划时刻加 interval 触发，执行跨过的节拍直接跳过，不补跑，同一工作流不并发。

```sh
uv run uvicorn rss_pipeline.app:app --port 8089 --workers 1 --no-access-log
```

### 运行记录

聚合详情顶部的「运行记录」进入独立页面，显示每轮时间、新增/过滤/动作失败数和状态，点击一轮可查看条目标题、链接、动作步骤、筛选分数/阈值及失败摘要。刷新按钮获取最新状态，列表每页 20 轮。首次成功抓取仍直接发布已有条目；这些新入库条目计入新增数，但没有动作执行记录。

聚合详情顶部的「流程」将来源、处理动作和 RSS 输出显示为配置概览，运行记录独立页面的画布将它们显示为节点链；桌面超宽时横向滚动，手机纵向排列。默认结构模式显示当前参数，点击动作可定位编辑卡。展开一轮运行记录后，画布叠加本轮执行计数；点击节点查看来源结果或逐条明细，每次先显示 50 条，可「显示更多」。「退出」回到结构模式，运行记录仍保留展开状态。参数来自当前配置；已移除或替换的历史动作会单独标记。本轮发布数按条目记录中的已发布状态统计，包含首次抓取直接发布、动作失败后继续处理并发布的条目，不是 RSS 当前保留总数。

每轮 UUID `run_id` 在抓取前生成并写入 `runs`，动作审计通过 `action_runs.run_id` 关联，条目快照存入 `run_entries`。`scheduled_at` / `started_at` / `finished_at` / `created_at` 均为 UTC Unix 秒数。`running` 表示进行中（异常退出也可能留下此状态），`ok` 表示成功，`partial` 表示部分来源或动作失败，`error` 表示所有来源失败或轮询发生致命错误。动作失败保持原有放行策略，异常摘要不包含可能携带密钥的原始错误消息。

需要管理令牌的只读接口：

- `GET /admin/api/workflows/{id}/runs?limit=20&offset=0`：按开始时间倒序返回 `runs`、`total`、`limit`、`offset`；limit 范围 1–100，offset 非负。
- `GET /admin/api/workflows/{id}/runs/{run_id}`：返回本轮来源结果及条目、动作明细；不属于该工作流或已清理的 run 返回 404。

已有 SQLite 自动迁移并先写入 `*.sqlite3.pre-runs.bak`（0600、保留原始备份）。旧动作行保留、run id 为空，created_at 使用迁移时刻；历史记录无法追溯关联到新生成的轮次。清理运行历史会级联清理对应的条目快照和动作记录，不删除已见 GUID，不会导致旧条目重复处理。备份不参与滚动清理。
