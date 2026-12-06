# Reader「返回列表」箭头修复报告

日期：2026-12-06。分支：`feature-reader-back-arrow`，基于任务开始时的 `2e1a686`。

## 修改文件与原因

| 文件 | 改动说明 |
| --- | --- |
| `rss_pipeline/reader_assets/reader.css` | 删除 `.back-button svg { transform: rotate(180deg); }`。按钮原有 SVG 本来就向左，是这条旋转规则使其显示成向右；删除后恢复 ←。保留 SVG 路径、描边、颜色、按钮样式、尺寸及间距。 |
| `rss_pipeline/reader_page.html` | Reader 的 CSS、JS 和图标 URL 统一从 `?v=20261206.5` 升到 `?v=20261206.6`，沿用现有版本格式。 |
| `rss_pipeline/reader_assets/sw.js` | 应用壳缓存名升级到 `rss-reader-shell-20261206.6`，预缓存资源 URL 同步升级。保留现有激活时删除旧 reader 缓存的逻辑，防止旧 PWA 应用壳继续引用旧 CSS。 |
| `rss_pipeline/reader_assets/manifest.webmanifest` | 图标 URL 同步到 `20261206.6`，与页面和预缓存清单保持一致；图标内容没有修改。 |
| `tests/test_pipeline.py` | 扩展现有 reader 路由测试：验证页面资源、manifest 图标和 service worker 缓存版本一致，全部资源可访问并保留 `Cache-Control: no-store`。 |
| `tests/browser_reader_back_arrow.py` | 新增可重复执行的 Chromium 回归检查和临时夹具服务器。按 SVG 最终屏幕坐标判断箭头方向，覆盖桌面/手机、浅色/深色、应用内返回和直接访问文章 URL 后返回。 |
| `REPORT.md` | 覆盖为本次改动、逐项方向核查及验证结果。 |

没有改动 reader JavaScript、导航事件处理、文章内容处理、服务端业务逻辑、管理界面或生产配置/数据。

## Reader 方向核查清单

核查范围：完整阅读 `reader_page.html`、`reader_assets/reader.js`、`reader.css`、`sw.js`、`manifest.webmanifest`、`icon.svg`；检索箭头字符、SVG、伪元素、transform 与方向相关文案；目视核查 PNG 图标和 Chromium 渲染。

| 元素 | 原方向或表现 | 结论 |
| --- | --- | --- |
| 文章页「返回列表」 | SVG 路径向左，但 CSS 旋转 180° 后实际向右 → | **已修复为 ←**。符合返回列表语义，保留原 SVG 实现。 |
| 顶部「刷新」SVG | 双弧循环箭头 | 符合刷新语义，无需改动。 |
| 刷新中的旋转动画 | `rotate(360deg)`，循环顺时针旋转 | 表示正在刷新，与文案一致，无需改动。 |
| 左上角「RSS 阅读」首页链接 | RSS 品牌图形，无导航箭头 | 链接回 `/reader`，不存在反向图标。 |
| CSS 品牌图形、SVG favicon、PNG 主屏幕图标 | RSS 圆点及向外扩散弧线 | 是订阅标识，无返回/前进语义，无需改动。 |
| 文章页「看原文」 | 纯文字，没有外链箭头 | 原文链接、新窗口打开行为正确，不存在反向图标。 |
| 文章正文内链接 | 保留文本；安全链接在新窗口打开，没有 reader 自动添加的方向图标 | 不存在 reader 提供的反向图标。 |
| 时间线文章条目（前往文章） | 整行可点击，无箭头 | 文案、点击进入文章的行为一致。 |
| 工作流筛选、全部文章筛选 | 标签及未读数字，无方向图标 | 无反向问题。 |
| 「将此工作流全部标为已读」 | 纯文字 | 无方向图标。 |
| 上一篇 / 下一篇、分页、前进控件 | 当前 reader 没有这些控件 | 已核查模板、脚本及样式，没有遗漏的左右箭头。 |
| 展开 / 收起 | Reader 界面没有自定义折叠控件；正文净化器允许原生 `details` / `summary` | 没有 reader 自定义箭头或旋转规则覆盖浏览器原生折叠标记，无反向实现。 |
| 空状态 ✓、来源及日期分隔符 `/`、未读竖线 | 非方向符号 | 无返回/前进/展开语义，无需改动。 |

除「返回列表」外，未发现其他需要修正的反向图标。

## 测试结果

- `.venv/bin/pytest -q`：**290 passed，1 failed**，17.28 秒。唯一失败是简报指定的既有问题 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`；未修改、跳过或规避该测试。
- `.venv/bin/ruff check rss_pipeline tests`：**通过**。
- `git diff --check`：**通过**。
- Chromium `159.0.8154.6` 本地回归：**4/4 通过**（1440×1000、390×844，各浅色/深色）。
- 同一 Chromium 对 staging 容器内隔离夹具回归：**4/4 通过**。

先在未删除旋转规则时运行新增浏览器回归，断言正确失败：最终 transform 为 `matrix(-1, 0, 0, -1, 0, 0)`，箭头尖端的屏幕 x 坐标位于尾部右侧。修复后上述 8 组检查均确认尖端位于左侧、箭杆水平；SVG 仍为 16×16 px，图标与文字间距仍为 7 px，按钮 padding 仍为 `0px 10px`。

每组同时检查：列表打开文章、应用内历史返回、直接文章链接的返回兜底、已读状态、原文链接目标与新窗口属性、无横向溢出、无 JavaScript/console 错误。已目视核查桌面深色和手机浅色截图，布局正常。

全量 pytest 还报告已有依赖弃用/可选依赖警告，以及 `.pytest_cache` 写入权限警告；没有因此修改环境或相关代码。

## Staging 隔离方式与证据

在现有 `staging-rss-pipeline-1` 容器的 `/tmp/reader-back-arrow-6vgyLD/` 放置候选代码，通过该目录的 `PYTHONPATH` 在独立端口 18091 启动夹具实例。使用 `Config` 夹具、临时 SQLite、固定条目和返回 304 的假 fetcher；配置路径显式指向临时目录，不读取现有 staging 配置，没有真实抓取或模型调用，也没有重启或替换现有 staging 服务。验证后已停止额外夹具实例。

通过 HTTP 验证 staging 返回的 CSS 与工作区候选 CSS 字节完全一致，SHA-256 为 `6b0308b47fd59f32b08e8b890f77a03c19e160c5b86e6153022cd3edd0af0ff6`。

证据目录：`/home/ubuntu/agent/ux/reader-back-arrow/`。

- `pytest.txt`：全量测试输出。
- `local-browser.txt`、`local/results.json`：本地 Chromium 结果。
- `staging-browser.txt`、`staging/results.json`、`staging.json`、`staging-server.log`：staging Chromium 结果、隔离实例位置与服务器日志。
- `local/`、`staging/` 各包含四张截图：`reader-back-1440-light.png`、`reader-back-1440-dark.png`、`reader-back-390-light.png`、`reader-back-390-dark.png`。

分支交由维护者审查、合并和部署；本次没有合并到 `main` 或部署生产。
