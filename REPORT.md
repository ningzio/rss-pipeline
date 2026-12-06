# T-17 — reader 时间单位与边界回归

分支：`agent/T-17`；工作基线：`74acc81`。

## 变更

- `relativeTime` 先将 `timestamp - Date.now()` 除以 1000，再以秒比较阈值、计算分钟/小时/天，明确避免毫秒与秒混用。
- 当前基线已经包含 T-11（`7c28796`）的时间实现，任务描述中的 `07872f0` 旧 `Intl.RelativeTimeFormat` 分支已被替换。本次统一量纲并补回归保护，沿用 T-11 的展示，不恢复旧分支：小于 1 分钟为“刚刚”；1 分钟至 7 天内为分钟/小时/天；7 天起显示日期，同年带 HH:mm，跨年带年份。未来时间仍使用“后”。
- 保留精确到秒的绝对时间 tooltip、文章日期、有效日期的 ISO `datetime`，以及无效/缺失日期的“时间未知”。没有修改 CSS、日期格式化函数或管线逻辑。
- 扩展现有 `tests/browser_reader_fixes.py`：21 个固定时钟 RSS 日期样本覆盖秒、分钟、小时、27 小时、天、周、月、年、当地年界和未来时间；34 个双向检查覆盖各切换点前后 1 毫秒及向下取整。另将单个浏览器 RSS 响应的 pubDate 改为无效字符串，检查列表、tooltip 和文章日期。
- reader HTML、manifest、Service Worker 及对应测试的资源版本同步为 `20261207.2`，确保已安装 PWA 获取新脚本。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| 修改前 `.venv/bin/pytest -q` | 290 passed，1 failed：仅已知 TTL 用例 |
| 修改后 `.venv/bin/pytest -q` | 290 passed，1 failed：仍仅已知 TTL 用例 |
| `.venv/bin/ruff check rss_pipeline tests` | 通过 |
| `git diff --check` | 通过 |
| 本地隔离 fixture，Chromium 159.0.8154.6 | 390/450/1440 × 浅/深色共 6 组通过 |
| staging 容器中的隔离 fixture，同版 Chromium | 同样 6 组通过；代码资源 SHA-256 与工作区一致 |
| 每组日期与边界 | 21 个 RSS 日期样本、34 个毫秒边界、缺失与无效日期全部通过 |
| PWA/既有链接/布局检查 | 通过，旧 shell cache 被替换为 `20261207.2` |
| JavaScript / 控制台错误 | 本地和 staging 均为 0 |
| 人为移除 `/ 1000` 的负向验证 | 新的 `assert_time_boundaries` 成功捕获单位混用 |

已知失败为 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`，与 AGENTS.md 声明及开工基线一致，未修改该测试。

所有正常日期均经 fixture Store → 应用 `/feeds/reader-fixes.xml` → 浏览器 RSS 解析 → 实际 DOM 展示核查。固定时钟为 `2026-12-06T12:00:00Z`，浏览器时区为 Asia/Shanghai。例如 RSS 的 `Sun, 06 Dec 2026 11:00:00 GMT` 显示“1小时前”，tooltip 为 `2026年12月6日 19:00:00`；`Sat, 05 Dec 2026 09:00:00 GMT` 显示“1天前”，tooltip 为 `2026年12月5日 17:00:00`。

staging 使用 `staging-rss-pipeline-1` 中临时目录的独立 fixture 进程、临时 SQLite/config 路径及固定测试令牌，通过本地转发供 Chromium 访问。未改动运行中的 staging 服务配置、生产数据或配置；fixture 进程验证后已终止。

## 证据与复现

- [日期、原始 RSS pubDate、边界与两处环境的结果](docs/screenshots/T-17/results.json)
- [1440 浅色：1 小时与 27 小时前](docs/screenshots/T-17/reader-1440-light-times.png)
- [390 深色：1 小时与 27 小时前](docs/screenshots/T-17/reader-390-dark-times.png)

```bash
uv sync --frozen
.venv/bin/pytest -q
.venv/bin/ruff check rss_pipeline tests
~/agent/browser-venv/bin/python tests/browser_reader_fixes.py --artifacts /tmp/T-17-reader
```

脚本自动启动并清理本地隔离服务；也支持 `--serve --host 0.0.0.0 --port <port>` 与 `--base-url <fixture-url>`，供 staging 重跑。使用机器已有的 Playwright 环境，无新增应用依赖或真实外部 RSS/AI 请求。
