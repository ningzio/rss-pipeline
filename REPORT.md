# RSS 阅读器 v1 完成报告

## 实现内容

- 新增公开阅读页 `GET /reader`（同时支持 `/reader/`）及公开目录接口 `GET /reader/api/feeds`。目录只返回每个工作流的 `id`、`title`，响应不包含订阅令牌、源地址或其他配置字段。
- 浏览器依序读取现有 `/feeds/<id>.xml`，解析标题、链接、guid、发布时间、`<source>` 和文章内容；优先使用 `content:encoded`，缺少时使用 `description`。描述中的 HTML 经元素和链接地址白名单处理后展示，保留常见标题、段落、引用、代码、图片等格式。
- 时间线跨工作流合并并按发布时间倒序排列，显示工作流和来源标签、相对时间及每个筛选项的未读数。选中某个工作流后可将它的全部文章标为已读。打开文章会立即标为已读，阅读页提供返回和「看原文」。
- 已读状态只写入浏览器 `localStorage`，单条键格式为 `rss-reader:read:v1:<URI 编码的 workflow id>:<URI 编码的 guid 或链接>`，值为 `1`。没有新增服务端已读数据或接口。
- 刷新只重新读取工作流目录和已发布 feed，不触发管线抓取。受令牌保护的工作流仍会出现在目录中；它们现有公开 feed 路径返回 404，阅读器会跳过无法读取的订阅。v1 不提供令牌输入框。
- 新增 PWA manifest、iOS 主屏幕图标和 service worker。service worker 仅缓存阅读器页面、manifest 与静态资源；feed 和目录 API 保持网络读取。浅色/深色配色跟随系统。静态资源使用 `?v=20261206.5`。

## 验证

- `.venv/bin/pytest -q`：269 passed，1 failed。唯一失败是已知的 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`；其余测试通过。
- `.venv/bin/ruff check rss_pipeline tests`：通过。
- 本地夹具实例使用两个工作流和三个 RSS 条目，包含长文、图片以及合并摘要和译文的正文。Chromium 桌面视口 1440×1000、手机视口 390×844 走查通过：时间线、工作流筛选、文章阅读、HTML 清理、图片加载、单篇打开即读、按工作流全部标为已读、刷新后的已读状态、离线应用壳和系统深色模式。无 JavaScript 错误；service worker 缓存不包含 feed 或目录 API。
- 未访问生产数据或配置；未部署。

## 走查截图

截图目录：`~/agent/ux/reader-shots/`

- `reader-timeline-desktop.png`：桌面时间线及未读数。
- `reader-article-desktop.png`：桌面长文、摘要与译文、引用、代码和图片。
- `reader-refresh-read-state.png`：刷新后保留的已读状态与未读数。
- `reader-timeline-mobile.png`：手机时间线。
- `reader-filter-mobile.png`：手机工作流筛选及全部标为已读后的状态。
- `reader-article-mobile.png`：手机阅读页。
- `reader-timeline-dark-mobile.png`：系统深色模式下的手机时间线。
