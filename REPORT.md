# T-15 阅读站体验审计与修复

完成 **14 个独立阅读端问题的闭环修复**：第一轮记录并修复 13 个，第二轮新增并修复 R15。R02 为实测正常的返回滚动场景，保留证据但不计入修复数；没有把同一根因的多端表现拆开计数。没有偏好类条目充数。

分支：`agent/T-15`。开工先执行 `git fetch origin main`，确认分支与最新 main **`07872f0`** 一致，包含 T-11 和两栏阅读成果。资源版本从 **`20261206.7` → `20261206.8`**，HTML、JS 注册地址、manifest 图标和 SW shell/cache 名同步更新。未合并 main。

改动仅涉及 `reader_page.html`、`reader_assets/*`、阅读端测试/fixtures，以及本报告和证据截图。没有改动管线、管理端、生产配置或生产数据；没有调用上游 feed 或 LLM。验证使用本地 FastAPI 实例，配置与 SQLite 均在临时目录，fixture fetcher 只返回 304。

## 环境与审计材料

- Chromium **159.0.8154.6**；桌面 **1440×1000**、手机 **390×844**，分别检查浅色和深色。另跨 **1023/1024** 断点检查选中文章、列表和横向溢出。
- 4 个工作流、34 篇文章：技术观察、山野摄影、长名称的城市研究工作流、空工作流。包含中英文长短标题、无空格英文长标题、真实山野照片、64px 小图、长文、长代码行和 8 列宽表格，以及双语翻译/摘要 artifacts；初始 4 篇已读、30 篇未读。
- 第二轮把技术工作流的最后一项替换为合法的“只有标题、没有正文”条目，条目总数不变。该新增案例在修复前另存 R15 截图。
- 照片 fixture 为 [Unsplash 图像](https://images.unsplash.com/photo-1464822759023-fed622ff2c3b?w=1200&q=75&fm=jpg)，保存在 `tests/fixtures/reader-mountain.jpg`；执行浏览器回归时从本地 fixture 路由读取，不访问图床。
- 保留既有视觉：背景 `#f6f7fb` / `#151821`、纸面 `#ffffff` / `#1c202b`、正文 `#202637` / `#e8eaf1`、分隔线 `#e5e8f0` / `#2c3240`，强调色沿用紫色；界面字体和正文衬线字体不换。保持桌面左列表右正文、手机单栏，修复布局和操作，不重做视觉。

## 问题总表

严重度：P1 为明显影响可用性或造成内容丢失错觉；P2 为可复现的阅读、操作或信息理解障碍。下表 **14 行均已修复**。

| 编号 | 类别 | 严重度 | 问题与复现 | 证据（修复前 → 后） | 根因 | 修复 | 修复后验证 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| R01 | 移动端操作 | P2 | 390 宽打开文章，没有上一篇/下一篇；读完只能先回列表。长文滚动后顶部返回操作也离开视野。 | [前](docs/screenshots/R01-before-390-dark-article.png) → [后](docs/screenshots/R01-after-390-dark-article.png) | 切换器默认隐藏，仅桌面媒体查询显示；导航条随正文滚走。 | 手机显示相同的上一篇/下一篇，导航条随阅读滚动保留，主要按钮触控高度至少 44px。切换替换当前文章历史，返回列表只需一次。 | 手机实际连续切换、首尾禁用、一次返回；桌面 j/k 保持有效；滚动 920px 后导航仍在视口。 |
| R03 | 刷新/阅读位置 | P2 | 打开长文滚动到 920px，点刷新后回到 0，丢失阅读位置。 | [前：刷新前](docs/screenshots/R03-before-1440-light-reading-position.png)、[前：刷新后](docs/screenshots/R03-before-1440-light-refresh-reset.png) → [后](docs/screenshots/R03-after-1440-light-refresh-reset.png) | 刷新结束重走 `showArticle`，无条件重建正文并清零滚动。 | 同一文章刷新保留滚动；正文未变时复用实际正文 DOM；主动切换文章才回顶部。 | 四组环境均为 **920→920**，断言正文节点身份不变，桌面侧栏 250px 位置也保留。 |
| R04 | 内容可用性 | P1 | 先正常读取 34 篇，再令技术订阅 503 并刷新，只剩 6 篇，当前文章也消失。 | [前](docs/screenshots/R04-before-1440-dark-failed-refresh.png) → [后](docs/screenshots/R04-after-1440-dark-failed-refresh.png) | 发起订阅请求前清空总集合，失败订阅没有结果替换回来。 | 按工作流在成功后替换条目；失败时保留该工作流上次文章和当前正文，并提示重试。目录读取失败也保留已有内容。 | 503 后仍 **34 篇**，当前标题不变；目录 503 同样保留；恢复请求后警告消失。 |
| R05 | 错误反馈 | P2 | 首次加载时让一个订阅失败，其他订阅正常，再选失败工作流，看到“暂时没有文章”。 | [前](docs/screenshots/R05-before-390-light-failed-feed.png) → [后](docs/screenshots/R05-after-390-light-failed-feed.png) | 空状态根据全局失败数和全局文章是否为空判断，无法识别当前工作流失败。 | 单独跟踪各工作流错误，区分真实空工作流、首次失败、保留旧内容与部分失败。提示明确的刷新重试方式。 | 新文档首次 503 后选失败工作流显示“订阅暂时不可用”；空工作流仍显示“暂时没有文章”；首次部分失败提示其他文章可读，不声称已有旧缓存。 |
| R06 | 加载/性能感 | P1 | 挂住目录中的第一个订阅，其他订阅健康，但列表一直空白，刷新一直不可用。 | [前](docs/screenshots/R06-before-1440-light-pending-feed.png) → [后：其他文章先到](docs/screenshots/R06-after-1440-light-pending-feed.png)、[后：首次加载提示](docs/screenshots/R06-after-1440-light-loading.png) | 顺序等待所有订阅后才渲染，没有请求期限；初始只有空列表。 | 最多 4 路并发，结果陆续显示；目录及订阅请求均有 12 秒期限；增加加载和继续阅读提示。 | 真正挂住请求直到超时：健康订阅的 **6 篇先可读**，可打开正文；12 秒后按钮恢复并显示部分失败。没有用立即 503 冒充超时。 |
| R07 | 键盘/无障碍 | P2 | 聚焦工作流筛选，Enter 选择后焦点落到 BODY，Tab 无法接着浏览相邻筛选。 | [前](docs/screenshots/R07-before-1440-light-filter-focus.png) → [后](docs/screenshots/R07-after-1440-light-filter-focus.png) | 每次筛选重新创建全部按钮，销毁了当前焦点节点。 | 复用已有筛选按钮并更新状态/计数；列表刷新也保留仍存在条目的焦点。 | Enter 后仍聚焦原按钮，Tab 到相邻摄影工作流；第一轮 `activeElement=BODY`，第二轮为 `BUTTON`。 |
| R08 | 响应式信息层级 | P2 | 手机选择长名称工作流，工具栏的“3 篇未读”被挤成多行，和批量已读操作争抢一行。 | [前](docs/screenshots/R08-before-390-light-long-workflow.png) → [后](docs/screenshots/R08-after-390-light-long-workflow.png) | 工具栏强行同行，标题、未读数和不能收缩的操作缺少换行约束。 | 允许工具栏/标题组换行，未读数保持完整一行，操作自然移到下一行。 | 长标题完整可读，未读数高度小于 20px；页面和列表面板无横向溢出。 |
| R09 | 列表数据显示 | P2 | 英文多段正文在预览中变成 `beginningFirst paragraph.Second paragraph.`，扫读时句子粘连。 | [前](docs/screenshots/R09-before-1440-light-excerpt.png) → [后](docs/screenshots/R09-after-1440-light-excerpt.png) | 对 HTML 直接取 `textContent`，块边界没有转换成空白。 | 提取摘要时保留段落、标题、列表、换行等边界，合并多余空白；每次解析 feed 时计算一次预览。 | 精确断言 `A small beginning First paragraph. Second paragraph.`；正文和 artifacts 的 HTML 顺序保持。 |
| R10 | 标题可读性 | P2 | 无空格的英文长标题在列表中只露出一小段，无法辨认后续版本/项目名。 | [前](docs/screenshots/R10-before-390-dark-long-title.png) → [后](docs/screenshots/R10-after-390-dark-long-title.png) | 标题容器裁剪溢出，却没有允许长单词换行。 | 对长单词允许自然断行，保留完整标题和既有字重层级。 | 第一轮标题 `scrollWidth=1044`、容器 338；修复后两者均 338，完整标题多行显示。 |
| R11 | 图片呈现 | P2 | 64×64 头像被放大到桌面正文 778px，手机也放大到约 301px，占据整个阅读区。 | [前](docs/screenshots/R11-before-1440-light-small-image.png) → [后](docs/screenshots/R11-after-1440-light-small-image.png) | 正文所有图片被强制 `width:100%`。 | 保留图片的自然/声明尺寸，仅使用 `max-width:100%` 和自动高度限制大图。 | 小图显示宽度精确为 **64px**；山野照片随正文缩小，显示比例与固有比例误差小于 0.01。 |
| R12 | 已读状态 | P2 | 两个阅读标签页，另一页读完文章后，原页仍显示未读和旧计数，容易重复阅读。 | [前](docs/screenshots/R12-before-1440-light-other-tab.png) → [后](docs/screenshots/R12-after-1440-light-other-tab.png) | 只在当前页面操作时刷新状态，没有订阅浏览器 storage 变化。 | 监听阅读键前缀和 storage 清空事件，更新条目、未读计数与批量操作。 | 用第二个真实标签页打开未读项，第一页无需刷新即转已读，未读总数减一。 |
| R13 | 深链接反馈 | P2 | 直接打开已不在订阅中的文章地址，静默退到普通列表，无法知道链接为何没打开。 | [前](docs/screenshots/R13-before-390-light-missing-link.png) → [后](docs/screenshots/R13-after-390-light-missing-link.png) | 找不到 key 时只调用列表展示，没有对应反馈。 | 缺失或格式损坏的文章链接显示原因与刷新/改选建议；正常回列表时清理提示。 | 有效深链接打开并能返回；不存在 key 和损坏编码显示提示；去掉 hash 后提示消失。 |
| R14 | PWA/缓存更新 | P1 | 模拟旧版本外壳缓存，在线重新打开仍看到旧页面；不同 `?v=` 的资源也可能命中旧文件。 | [前](docs/screenshots/R14-before-1440-light-stale-shell.png) → [后](docs/screenshots/R14-after-1440-light-fresh-shell.png) | 导航始终 cache-first，资源匹配使用 `ignoreSearch:true`，绕过版本参数。 | 导航优先取网络并更新可离线外壳，离线才回退缓存；静态资源精确匹配版本。同步版本并清理旧 shell cache。 | 真实 SW 下给缓存写入“旧版缓存”标记，在线重开取到新页面；新查询不取旧 CSS 标记；仅余 `.8` cache；离线外壳可开且数据失败明确。 |
| R15 | 文章空状态 | P2 | 第二轮新增：合法的仅标题条目打开后只有标题和大片空白，看起来像尚未加载。 | [前](docs/screenshots/R15-before-390-dark-empty-body.png) → [后](docs/screenshots/R15-after-390-dark-empty-body.png) | 详情只渲染正文片段，缺少正文为空的状态。 | 明确提示“未提供正文”，有原文地址时引导“看原文”，没有地址时如实说明；图片正文不会误判为空。 | 标题条目显示说明，原文链接正确；带照片、代码、翻译与摘要的正文不显示该提示。 |

R04 与 R05 分别是“已有数据被清空”和“首次无数据时错误被解释为空”，根因和复现前提独立；没有把两种屏幕尺寸或多处未读数字分别计数。R06 将串行阻塞、缺少期限与空白等待作为一个加载体验问题处理；R01 将手机连续阅读入口和阅读中可达性作为一个问题处理。

## 两轮走查记录

### 第一轮：先使用、记证据，再修改

1. 在未修改的 `07872f0` 启动隔离实例，完成四组首次打开与快速扫列表。先记录 R07–R10 的焦点、工具栏、摘要和标题问题。
2. 连续打开文章，读 artifacts、代码/表格和长文，尝试按钮与 j/k。手机发现 R01；长文刷新发现 R03；摄影和小图发现 R11。四组截图在修复前保存。
3. 开第二标签页读文章，原页状态不变，记录 R12。模拟单订阅失败并刷新，34 篇变成 6 篇，记录 R04；选失败工作流仍显示普通空状态，记录 R05。
4. 用不存在的文章 key 直接打开，记录 R13。真正挂起第一个订阅，列表一直为空且后续请求未开始，记录 R06。单独启用真实 SW、种入代表旧部署的缓存副本，在线重开仍见旧标记，记录 R14。缓存标记只存在测试浏览器，未写入产品文件。
5. 返回列表滚动实测正常：手机前后均为 **1819px**，列为 **R02 通过项**，没有计入修复。空工作流、双语顺序、代码/表格内部滚动、左右面板独立滚动也先记为通过。

第一轮问题清单就是总表中 R01、R03–R14 共 13 项。交互测量见 [第一轮 JSON](docs/screenshots/T-15-round1.json)，PWA 原始结果见 [缓存复现 JSON](docs/screenshots/T-15-pwa-before.json)。所有修复前截图均在对应改动之前采集。

### 第二轮：复查并继续找问题

1. 四组重新走相同路径，复查第一轮 13 项。滚动 **920→920**，长标题无内部裁剪，64px 图不再放大，跨标签页自动同步；刷新失败仍保留 34 篇，失败工作流有明确错误状态。阶段性实测见 [第二轮 JSON](docs/screenshots/T-15-round2.json)。
2. 继续读到列表末尾，加入并打开仅标题条目，发现 **R15 空白正文**。先保存修复前图，再补空正文说明，重新验证照片和 artifacts 不被误判。
3. 追加极端路径：首次目录等待、挂起一个订阅直到真实 12 秒超时、首次部分失败、目录失败后恢复、缺失/损坏深链接、多个文章后一次返回、跨断点缩放、在线更新/离线启动。进一步核对失败文案，避免首次失败时错误声称“保留上次文章”。
4. 自动断言页面及两个可见面板均无横向溢出；宽代码块和表格在内部滚动。检查四组最终截图的标题、操作层级、照片比例、浅深色对比和版面，没有明显视觉破损。Safari 刘海/底部安全区已用 `env()` 保留空间；本次实际浏览器验证为 Chromium，不声称做过实体 iPhone 验证。

最终回归覆盖第一轮清单和第二轮新发现，见 [Chromium 回归结果](docs/screenshots/T-15-regression-results.json)。

## 四组截图索引

每组都保留列表、文章和摄影内容。图片为原始 Chromium 截图；没有裁图或添加标注。

| 环境 | 首次列表 前 / 后 | 文章 前 / 后 | 摄影 前 / 后 |
| --- | --- | --- | --- |
| 1440 浅色 | [前](docs/screenshots/R00-before-1440-light-list.png) / [后](docs/screenshots/R00-after-1440-light-list.png) | [前](docs/screenshots/R01-before-1440-light-article.png) / [后](docs/screenshots/R01-after-1440-light-article.png) | [前](docs/screenshots/R00-before-1440-light-photo.png) / [后](docs/screenshots/R00-after-1440-light-photo.png) |
| 1440 深色 | [前](docs/screenshots/R00-before-1440-dark-list.png) / [后](docs/screenshots/R00-after-1440-dark-list.png) | [前](docs/screenshots/R01-before-1440-dark-article.png) / [后](docs/screenshots/R01-after-1440-dark-article.png) | [前](docs/screenshots/R00-before-1440-dark-photo.png) / [后](docs/screenshots/R00-after-1440-dark-photo.png) |
| 390 浅色 | [前](docs/screenshots/R00-before-390-light-list.png) / [后](docs/screenshots/R00-after-390-light-list.png) | [前](docs/screenshots/R01-before-390-light-article.png) / [后](docs/screenshots/R01-after-390-light-article.png) | [前](docs/screenshots/R00-before-390-light-photo.png) / [后](docs/screenshots/R00-after-390-light-photo.png) |
| 390 深色 | [前](docs/screenshots/R00-before-390-dark-list.png) / [后](docs/screenshots/R00-after-390-dark-list.png) | [前](docs/screenshots/R01-before-390-dark-article.png) / [后](docs/screenshots/R01-after-390-dark-article.png) | [前](docs/screenshots/R00-before-390-dark-photo.png) / [后](docs/screenshots/R00-after-390-dark-photo.png) |

R02 正常返回的对照：[修复前](docs/screenshots/R02-before-390-light-return-list.png)、[最终](docs/screenshots/R02-after-390-light-return-list.png)。空工作流最终截图：`R00-after-{1440,390}-{light,dark}-empty-workflow.png`。

## 测试结果与复现命令

| 检查 | 结果 |
| --- | --- |
| 开工最新 main：`.venv/bin/pytest -q` | **290 passed，1 failed**；仅已知 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl` |
| 完成后：`.venv/bin/pytest -q` | **290 passed，1 failed**；同一 TTL 用例，其他全部通过，无回退 |
| `.venv/bin/ruff check rss_pipeline tests` | **通过** |
| 新增 `tests/browser_reader_audit.py` | **通过**；四组交互、实际请求超时、真实 SW 在线/离线、焦点/未读/滚动/尺寸断言 |
| 既有 `tests/browser_reader_two_pane.py` | **通过**；四组两栏/单栏、独立滚动、只读安全、j/k 与输入保护、批量已读、浏览器历史、断点、PWA |
| 既有 `tests/browser_reader_back_arrow.py` | **通过**；1023/390 × 浅深色，渲染箭头仍向左、正常返回和深链接返回 |
| JavaScript / 意外控制台错误 | **0 / 0**；人为 503 的网络错误单独记录，不混为 JS 错误 |
| `git diff --check` | **通过** |

资源版本变更同步更新了既有 HTTP shell 测试的明确版本断言；没有弱化断言或跳过测试，也没有改 TTL 测试。

```bash
uv sync --frozen
.venv/bin/pytest -q
.venv/bin/ruff check rss_pipeline tests
~/agent/browser-venv/bin/python tests/browser_reader_audit.py
~/agent/browser-venv/bin/python tests/browser_reader_two_pane.py --artifacts /tmp/T-15-two-pane
~/agent/browser-venv/bin/python tests/browser_reader_back_arrow.py --artifacts /tmp/T-15-back-arrow
```

浏览器解释器使用本机已有的 Playwright 环境。新增脚本自动启动/终止隔离 fixture 服务，也支持 `--base-url` 和 `--artifacts`。单独使用 fixture：`.venv/bin/python tests/reader_audit_fixture.py --port 8815`。测试数据、临时管理令牌均为固定 fixture 值，未使用真实密钥。

结果文件：[验证摘要](docs/screenshots/T-15-validation.json)、[新增回归](docs/screenshots/T-15-regression-results.json)、[既有两栏回归](docs/screenshots/T-15-two-pane-results.json)、[返回箭头回归](docs/screenshots/T-15-back-arrow-results.json)。

## 遗留发现与范围说明

- **上游数据发现 U01，未计入修复：图片尺寸被清洗器丢弃。** 用带 `width="1200" height="800"` 的 HTML 经过现有 `clean_html`，结果只剩 `src/alt`，见 [输入/输出证据](docs/screenshots/T-15-upstream-image-dimensions.json)。阅读端没有足够数据为尚未加载的照片预留准确比例，首次加载无尺寸图仍可能使下方内容移动。本轮没有改管线、猜比例或给特定 feed 写 hack。建议校验并保留安全宽高，已提出后续草稿 **T-16**。
- **基线时间单位异常 L01，未计入修复。** T-11 现有相对/绝对时间格式原样保留。审计观察到约一小时前条目显示“本月”，约 27 小时前显示“今年”；`relativeTime` 的毫秒差与秒阈值比较不一致。可对照 [基线列表](docs/screenshots/R00-before-1440-light-list.png) 和 [标题条目](docs/screenshots/R15-before-390-dark-empty-body.png)。遵循任务“时间格式等勿重复改”的要求，本轮没有顺便重写这部分，已提出独立草稿 **T-17**，建议只修单位换算并加固定时钟边界测试。
- 本次使用真实感 fixture，不声称已扫描生产 feed，也没有把未核实的生产重复条目/乱码写成发现。第一轮返回滚动、双语顺序、代码/宽表格溢出处理等通过项不计入修复数量。
- 失败时保留的文章来自当前页面内存；刷新整个页面后若仍无网络，会明确报错，不假装有离线订阅数据。feed/API 响应继续不进入 SW 缓存。

## 偏好类

未将配色、字号风格、卡片形状或标题前缀个人偏好作为问题计数。没有改文章标题前缀、上游内容、artifacts 合并方式或 T-11 的时间展示格式。
