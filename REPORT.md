# Reader 双栏布局与文章切换报告

日期：2026-12-06。分支：`feature-reader-two-pane`。基线：`origin/main` 的 `c900f26`（返回箭头修复）。任务开始时 harness 已处于该分支，工作区干净；拉取 `origin/main` 后确认分支与它完全一致，再开始修改。

## 改动

- **桌面 ≥1024px**：占满可用宽度的 master-detail 布局；左栏固定 400px，工作流筛选与未读计数保留在顶部，文章列表独立滚动；右栏正文独立滚动并居中。1440px 下正文实际宽度为 778px，阅读纸张外宽上限 860px。
- 首次进入右栏显示选择文章的提示，不自动打开文章或消耗未读数。点击列表在原文档内更新正文，保留左侧实际 DOM 节点、焦点和滚动位置；使用 `aria-current` 和主题色背景高亮当前篇。
- 沿用现有 localStorage key 和已读逻辑，打开即标记已读，条目状态、总未读数和各工作流未读数即时更新；刷新后保持已读状态并恢复深链接文章。
- 右栏提供「上一篇 / 下一篇」，严格按当前筛选后的列表顺序切换，到边界禁用对应按钮。桌面支持 `j` 下一篇、`k` 上一篇，编辑输入框时不触发；方向键保持浏览器的滚动行为。
- 桌面用 History API 的 `replaceState` 更新文章 hash 深链接，无整页请求，也不因逐篇阅读累积历史条目。手机继续用 `pushState`，保留「列表 → 文章 → 返回列表」及浏览器前进/后退；直接打开文章链接也能返回列表。另设历史标记处理桌面缩窄到手机后的返回兜底。
- 工作流切换后，若当前文章不在新列表里，右栏显示选择提示；批量已读、刷新、空列表和受保护订阅跳过逻辑保留。窗口跨越 1024px 断点时即时切换布局。
- 保留现有安全净化、原文链接、AI 翻译/AI 摘要顺序与标签、系统深色主题、PWA 与公开阅读站权限边界。原有返回 SVG 路径和方向未修改。

## 文件

| 文件 | 内容 |
| --- | --- |
| `rss_pipeline/reader_page.html` | 列表滚动容器、右栏占位、前后篇按钮；现有筛选与已读控件仍在左栏；资源引用升级。 |
| `rss_pipeline/reader_assets/reader.css` | 1024px 双栏断点、独立滚动、正文宽度和当前条目高亮；窄屏继续沿用原有布局。 |
| `rss_pipeline/reader_assets/reader.js` | 响应式视图状态、原地更新已读/选中态、筛选顺序导航、j/k、桌面/手机 History API 分流。 |
| `rss_pipeline/reader_assets/sw.js` | 缓存名及预缓存 URL 升级；保留旧 reader 缓存清理和不缓存订阅数据的逻辑。 |
| `rss_pipeline/reader_assets/manifest.webmanifest` | 图标 URL 同步升级。 |
| `tests/test_pipeline.py` | 扩展公开阅读站/PWA 测试，验证页面、manifest、图标、SW 注册、预缓存版本完全一致，旧版本不再被引用。 |
| `tests/browser_reader_two_pane.py` | 新增可重复执行的真实 Chromium 回归及临时夹具服务器，支持 `--base-url` 验证 staging 隔离实例。 |
| `tests/browser_reader_back_arrow.py` | 箭头检查改为 1023px 与 390px，覆盖单栏断点上界和手机；1440px 双栏由新增回归覆盖。 |
| `REPORT.md` | 覆盖为本次报告。 |

未改服务端业务逻辑、管理端静态资源或真实配置/数据；没有合并 main 或部署生产。

## 资源版本

统一从 `20261206.6` 升级为 **`20261206.7`**：

- HTML 的 CSS、JS、favicon、apple-touch-icon URL。
- HTML 的 manifest URL（新增显式版本参数）。
- manifest 内两个图标 URL。
- SW 注册 URL（新增显式版本参数）。
- SW 缓存名 `rss-reader-shell-20261206.7` 与全部版本化预缓存 URL，包括 manifest。

保留无 query 的 manifest 预缓存别名以兼容该公开入口；全部带版本的引用均为 `.7`。Chromium 已实际验证新 worker 激活、缓存名正确，以及版本化 manifest/CSS/JS/图标进入预缓存。

## 验证结果

| 验证 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q` | **290 passed，1 failed**，17.29s。唯一失败为已知 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`，未追查、修改、跳过或规避；基线不回退。 |
| `.venv/bin/ruff check rss_pipeline tests` | **通过**。 |
| `git diff --check` | **通过**。 |
| 新 Chromium 回归：本地 | **4/4 通过**：1440×1000、390×844，各浅色/深色。 |
| 新 Chromium 回归：staging 隔离实例 | **4/4 通过**：同上。 |
| 原箭头 Chromium 回归：本地 | **4/4 通过**：1023×1000、390×844，各浅色/深色；箭头尖端屏幕坐标始终位于左侧，SVG 16×16px、间距 7px、padding `0px 10px` 保持不变。 |

Chromium 版本：`159.0.8154.6`。所有场景无 JavaScript 错误、无意外 console 错误、无横向溢出。夹具中的受保护订阅刻意返回 404，测试只排除该固定 URL 的预期资源错误，其余 console error 一律失败。

pytest 的 3 条警告为现有依赖弃用、可选 SOCKS 依赖与 `.pytest_cache` 目录写权限问题。

### 新增浏览器断言

- 桌面首篇/第二篇切换期间：左列表与右文章同时可见、主文档网络导航请求为零、document marker 不变、左侧第二篇仍为同一 DOM 节点。
- 当前篇唯一高亮且已读，其他条目取消选中；总未读数及工作流未读数即时递减，重新加载后已读与 hash 文章恢复。
- 测量 400px 左栏和 700–780px 正文范围；正文在右栏内居中。
- 分别滚动两个面板；前后篇按钮、j/k 和点击可见列表条目后，左栏 `scrollTop` 保持 410px。
- 当前筛选内前后篇顺序、首尾禁用、工作流批量已读、空工作流、受保护工作流跳过、刷新后的当前文章与已读状态。
- 1024px/1023px 精确断点、打开文章后缩窄的返回兜底、无效 hash 的安全兜底。
- 手机单栏、向左箭头、工作流筛选、返回、浏览器后退/前进、直接文章深链接返回；手机不会触发桌面 j/k。
- AI 翻译在正文前、AI 摘要在正文后，中文标签与内容保留。
- 实际 PWA worker 和缓存资源均为 `.7`；公开页面不包含管理令牌或订阅令牌值，请求不携带 token、不访问 `/admin`，也没有任何外部网络请求。

### 复现命令

```sh
.venv/bin/pytest -q
.venv/bin/ruff check rss_pipeline tests
~/agent/browser-venv/bin/python tests/browser_reader_two_pane.py --artifacts /tmp/reader-two-pane-check
~/agent/browser-venv/bin/python tests/browser_reader_back_arrow.py --artifacts /tmp/reader-back-arrow-check
```

## Staging 隔离

候选代码复制到 `staging-rss-pipeline-1:/tmp/reader-two-pane-8qBn4y/`，通过独立 `PYTHONPATH` 在容器内 18092 端口运行新增夹具服务器。临时配置与 SQLite 位于它新建的临时目录；夹具包含 24 篇主工作流文章、3 篇第二工作流文章、受保护工作流和空工作流。固定 fetcher 只返回 304，使用测试专用的合成令牌，没有真实订阅抓取或模型调用。

通过临时本地 HTTP 转发运行 Chromium，既没有覆盖或重启现有 staging 服务，也没有读取或修改生产配置/数据；测试后已停止独立夹具进程和转发服务。

HTTP 返回资源与工作区字节完全相同：

- `reader.css` SHA-256：`78524380c66cd6970066a6ddf1e1e8fd07cd62f40fa2c7a49fc41b7ec9676180`
- `reader.js` SHA-256：`dda67e6208566ebe8e66283aab75ca4cc2c138a99438f40bec9226db7a5ee6d6`

## 截图与日志（均在仓库外）

证据根目录：`/home/ubuntu/agent/ux/reader-two-pane/`。

本地截图已目视自检，桌面双栏、当前篇高亮、正文行宽、深浅主题与手机返回均正常。下列为主要验收截图：

- 桌面 1440 双栏全景：`/home/ubuntu/agent/ux/reader-two-pane/local/reader-1440-light-overview.png`
- 桌面 1440 打开第二篇：`/home/ubuntu/agent/ux/reader-two-pane/local/reader-1440-light-article.png`
- 手机 390 文章页：`/home/ubuntu/agent/ux/reader-two-pane/local/reader-390-light-article.png`
- 手机 390 列表：`/home/ubuntu/agent/ux/reader-two-pane/local/reader-390-light-list.png`

`local/` 和 `staging/` 各含上述场景的 light/dark 截图共 8 张及 `results.json`。`back-arrow/` 含 4 张箭头截图及 `results.json`。

根目录另有 `pytest.txt`、`ruff.txt`、`back-arrow.txt`、`staging-browser.txt`、`staging-server.log`、`staging.json`。其中 staging 元数据记录隔离路径、临时端口与资源校验值。
