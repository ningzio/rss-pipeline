# T-11 阅读站链接、时间和窄屏列表修复

日期：2026-12-06。任务分支：`agent/T-11`。

## 依赖与范围

最初执行 `git fetch origin` 后未找到 `origin/feature-reader-two-pane`，依任务要求请求澄清并停止。收到放行后，再次 fetch，将任务分支从 `c900f26` 快进到 `origin/main` 的 `07872f0`（已验收的双栏改造，资源版本 `20261206.7`），再开始实现。

本次只修改公开阅读站静态资源、相关回归及本报告。未改管理端、抓取/动作链、存储格式、生产数据或配置；未合并 main，未部署生产。

## 根因证据与改动

### 1. 正文及 artifacts 链接

基线隔离 Chromium 检查中，标准绝对地址 `<a href="https://…">` 保留了 href，点击能够创建新页面。复现的具体缺陷为：

- `copySafeNode` 将文本节点原样复制，正文、X 帖及 text artifacts 中的裸 URL 没有锚点。
- `safeWebURL` 总以 `window.location.href` 为基准。例如来源文章是 `https://source.example.org/news/post`，正文 `/relative` 却变成阅读站自身的 `/relative`；本地 HTTP 阅读页还会把 `//cdn.example.org/info` 补为 HTTP，丢失来源 HTTPS 协议。
- 不允许的协议返回空字符串，但 `allowAttribute` 仍写入 `href=""`；无效锚点呈链接颜色，点击会指向阅读页自身。

修复：

- 解析时保存文章基准 URL：优先原文链接，再回退 RSS `source@url`、channel link。相对原文链接同样先按来源解析。
- 正文和 artifacts 共用同一净化路径，href/src 按该基准补全；既有绝对地址保持原值。
- 在普通文本节点识别 HTTP(S) 裸 URL，保留中文/英文句尾标点及平衡括号；跳过已有锚点和 pre/code/kbd/samp，避免嵌套链接或改动代码示例。
- 所有有效锚点设置 `target="_blank" rel="noopener noreferrer"`。非法/空 URL 不写入 href，只有实际带 href 的锚点应用链接颜色。
- 原有标签/属性允许列表、DROP_CONTENT、HTTP(S) 协议限制及 CSP 保持；javascript（含字符实体/制表符混淆）、data、vbscript、file、blob、脚本/事件属性继续拦截。不会根据被拒绝锚点的文字重新激活它。

### 2. 时间具体化

基线 `relativeTime` 用 `Date.parse` 得到的**毫秒差**直接与**秒数阈值**比较，错误选择月/年单位，再配合 `numeric:auto` 得到“本月”。文章页也调用了同一粗粒度函数。

现改为统一毫秒阈值并向下取整，采用 zh-CN 文案与 24 小时制：

- 小于一分钟：刚刚；24 小时内：N 分钟前 / N 小时前。
- 24 小时至不足 7 天：N 天前。
- 至少 7 天且同年：M月D日 HH:mm。
- 跨年：YYYY年M月D日。
- 文章页及列表 tooltip：YYYY年M月D日 HH:mm:ss；两处 datetime 均使用同一发布时间的 ISO 值。
- 列表与正文均使用访问者浏览器的本地时区。缺失/无效日期显示“时间未知”；未来日期使用“后”。

### 3. 窄屏列表裁切

基线回归夹具在 390px 下测得：标题可见宽 338px、scrollWidth 2856px；摘要可见宽 338px、scrollWidth 2161px。长链接/无空格串没有可换行点，又被原有 overflow:hidden 截掉。

为列表容器、条目和标题/摘要补充局部 `min-width:0`，标题及摘要使用 `overflow-wrap:anywhere`。标题完整换行，摘要继续沿用原有两行摘要策略。规则同时覆盖手机与桌面双栏左栏，保留原有排版与交互。

## 资源版本

从双栏基线 `20261206.7` 递增至 **`20261206.8`**。HTML 的 manifest/CSS/JS/图标引用、manifest 图标 URL、SW 注册 URL、SW 预缓存 URL 全部同步；缓存名为 `rss-reader-shell-20261206.8`。

pytest 验证所有资源引用一致且不再引用 `.7`。Chromium 预先建立 `.7` 缓存，再验证实际 worker 激活及旧缓存清理，只留下 `.8`。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q` | **290 passed，1 failed**，17.97s。唯一失败为已知 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`，未修改、跳过或规避。 |
| `.venv/bin/ruff check rss_pipeline tests` | **通过**。 |
| `git diff --check` | **通过**。 |
| 新增 `browser_reader_fixes.py`：本地 | **6/6 通过**，390/450/1440，各浅色/深色。 |
| 新增 `browser_reader_fixes.py`：staging 隔离夹具 | **6/6 通过**，同上。 |
| 既有 `browser_reader_two_pane.py` | **4/4 通过**，1440/390，各浅色/深色。 |
| 既有 `browser_reader_back_arrow.py` | **4/4 通过**，1023/390，各浅色/深色。 |

Chromium：`159.0.8154.6`。所有成功场景无 JavaScript 错误或 console error。pytest 的一条警告为现有可选 SOCKS 依赖提示。

新增 Chromium 回归包含：

- 每场景实际点击 12 个正文/裸 URL/artifacts 链接和 10 个经过 RSS 抓取清洗的正文链接；断言 href、target、rel、新页面 URL、目的页夹具内容及 `window.opener === null`，原阅读页 URL 不变。覆盖 t.co、普通外链、根/目录相对路径、查询/片段、`//` 地址、译文链接与 text 摘要裸 URL。
- 缺少原文地址时，断言相对链接回退到 source URL。
- 危险协议不产生可执行 href；不保留脚本、事件属性；代码块不自动生成链接，已有锚点不嵌套，危险锚点文本不重新链接。
- 固定时钟 `2026-12-06T12:00:00Z`、时区 Asia/Shanghai：12 组样本覆盖刚刚、1/59 分钟、1/23 小时、1/6 天、精确 7 天边界、浏览器时区跨年边界、往年、未来和未知时间；逐项断言列表文字、tooltip、文章完整日期及 ISO datetime 一致。
- 逐条测量标题首字 Range、条目、标题和摘要边界；首字位于容器/视口内，长串没有隐藏的水平宽度；同时检查整个 document 和列表滚动容器。

| 宽度 | document.scrollWidth / innerWidth | 列表 scrollWidth / clientWidth |
| --- | --- | --- |
| 390 | 390 / 390 | 358 / 358 |
| 450 | 450 / 450 | 418 / 418 |
| 1440 | 1440 / 1440 | 344 / 344（400px 左栏内含 padding/滚动条） |

## Staging 隔离

将候选代码复制到 `staging-rss-pipeline-1:/tmp/reader-t11-W8AAUe/`，以独立 PYTHONPATH 和随机端口 54813 启动本回归的夹具服务器。配置路径、SQLite、secret store 都在新建临时目录；管理密钥为固定测试值；fetcher 始终返回 304，不访问实际订阅或模型。

通过临时 localhost TCP 转发运行真实 Chromium，使 PWA 检查具备安全上下文。外部目标页由 Playwright 在浏览器上下文内本地 fulfill，无外部导航网络流量。已有 staging 服务未被覆盖、重启或改配置；验证后夹具进程和转发已停止。

HTTP 响应与工作区文件 SHA-256 完全一致：

- reader.css：`a60c80d6e1a20539ed7f70b6f93172422a59b7f2336675cff9c935f7658ae4bb`
- reader.js：`5fdffb089f161bb04ca02031cb8612ca983ae15803a9a24389bfad52d2769fcc`

## 截图、日志与复现

证据根目录：`/home/ubuntu/agent/ux/T-11/`。验收截图已目视检查：

- 450px 列表：`/home/ubuntu/agent/ux/T-11/staging/reader-450-light-list.png`
- 桌面文章页：`/home/ubuntu/agent/ux/T-11/staging/reader-1440-light-article.png`
- 390px 列表：`/home/ubuntu/agent/ux/T-11/local/reader-390-light-list.png`

`local/` 与 `staging/` 各有 12 张深浅色列表/正文截图及 results.json；`two-pane/` 和 `back-arrow/` 保留既有回归截图及结果。根目录另有 `baseline.json`、基线截图、`pytest.txt`、`ruff.txt`、各浏览器日志、`staging.json` 和 staging 服务日志。

```sh
.venv/bin/pytest -q
.venv/bin/ruff check rss_pipeline tests
~/agent/browser-venv/bin/python tests/browser_reader_fixes.py --artifacts /tmp/reader-fixes
~/agent/browser-venv/bin/python tests/browser_reader_two_pane.py --artifacts /tmp/reader-two-pane
~/agent/browser-venv/bin/python tests/browser_reader_back_arrow.py --artifacts /tmp/reader-back-arrow
```

新增脚本也支持 `--serve --host 0.0.0.0 --port PORT` 和 `--base-url URL`，便于复用临时 staging 夹具；浏览器入口使用 HTTPS 或 localhost 安全上下文以覆盖 SW。
