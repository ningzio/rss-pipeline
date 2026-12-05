已完成管理页「记住管理令牌」。工作分支为 `feature-remember-token`，基于派发时最新的 `main`：`0e7d398ea92f457e174bc3f5e2211f5924a27fac`；已通过 `git fetch origin main` 核对。未合并到 `main`。

变更仅涉及管理页前端及本报告：

- `rss_pipeline/admin_page.html`：增加默认不勾选的「记住管理令牌」复选框，更新前端资源版本。
- `rss_pipeline/admin_assets/admin.css`：复用现有复选框样式，适配解锁表单。
- `rss_pipeline/admin_assets/admin.js`：手动解锁与自动恢复共用鉴权流程；勾选且解锁成功后保存到 `localStorage` 的 `rss-pipeline-admin-token`；不勾选时清除旧值，令牌仅保留在内存中。
- 页面加载时使用已记住的令牌请求 `GET /admin/api/config` 等原有鉴权接口，成功后进入配置界面。收到 401 时清除已存令牌，并提示「已记住的管理令牌已失效，请重新输入。」锁定时同步清除已存令牌并重置复选框。
- 暂时性服务错误保留已记住的令牌；浏览器禁止存储时仍可解锁，并提示刷新后需要重新输入。

后端接口和令牌机制未改动。

浏览器验证使用 Playwright 驱动真实 Chromium `159.0.8154.6`（headless），连接本地 Uvicorn 应用 `http://127.0.0.1:18765/admin`，使用独立测试配置与测试令牌。以下检查全部通过：

| 场景 | 结果 |
| --- | --- |
| 初次打开管理页 | 显示解锁表单，复选框默认不勾选，无自动鉴权请求 |
| 勾选记住 → 解锁 → 刷新 | 成功后写入令牌；刷新发出带该令牌的配置请求并获得 200，直接进入配置界面 |
| 锁定 → 刷新 | 立即清除已存令牌；刷新后显示解锁表单 |
| 不勾选 → 解锁 → 刷新 | 解锁期间不保存令牌；刷新后显示解锁表单 |
| 已有旧令牌，再选择不勾选并解锁 | 清除旧值；刷新后显示解锁表单 |
| 勾选记住但输入错误令牌 | 鉴权失败，未保存错误令牌 |
| 加载已失效令牌 | 真实接口返回 401；清除旧值，显示轻提示；再次刷新不重复尝试 |
| 自动恢复时模拟配置接口 503 | 保留已存令牌；之后不勾选并成功解锁会清除旧值 |
| 模拟浏览器禁止 localStorage | 可正常解锁和锁定；提示无法记住，刷新后显示解锁表单 |
| 390px 宽度的移动端视口 | 复选框可见，无横向溢出 |

浏览器检查全程无未捕获的 JavaScript 异常。截图及检查结果保存在本地已忽略目录 `.venv/remember-token-check/`。

测试与检查结果：

- 修改前执行 `.venv/bin/python -m pytest -q`：75 passed，1 failed。
- 修改后执行 `.venv/bin/python -m pytest -q --basetemp=.venv/remember-token-check/pytest`：75 passed，1 failed。
- 两次唯一失败均为任务说明中允许的已知失败 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`：第 222 行期望 HTTP 200，实际为 404。未修改该测试或相关后端代码。
- `.venv/bin/python -m ruff check .`：通过。
- `git diff --check`：通过。
