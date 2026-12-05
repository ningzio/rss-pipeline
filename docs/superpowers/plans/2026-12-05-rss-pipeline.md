# RSS Pipeline Implementation Plan

**目标**　把多个 RSS/Atom 源加工成 Folo 可订阅的 RSS 2.0。本文对应对话中的《RSS 加工管线 — 设计规格 v1》与后续 FastAPI、Gemini Decision 1 和 Web UI 决定。

**架构**　YAML 用 Pydantic 校验。一个 FastAPI 进程启动每个 workflow 的轮询任务，每个 workflow 写入独立的 SQLite 文件。轮询和 action 可独立测试，未来管理界面复用配置与状态。

**技术栈**　Python 3.12、FastAPI、SQLite、feedparser、Trafilatura、nh3、aiohttp、httpx 和 Docker。

## 验收重点

- 每个源第一次成功返回时原样出刊，并建立自己的条件请求状态。失效或畸形的响应不替换上次的验证值。
- 同一上游 GUID 可以出现在不同源内。同一源的同一条目跨重启保持身份与处理结果。
- 验证值与入队在同一事务中提交。重启收到 304 后，依然处理 SQLite 中的待处理条目。
- 远端 AI 调用开始前记录执行状态。若结果未确认时进程中断，恢复时保留当前条目内容并继续。
- Action 注册由模块发现完成。Gemini 的高分跳过结果结束 action 链。超时、异常返回和不明确的结果放行。

## Task 1 — Workflow 和 RSS

- [x] 给多源初始化、条件请求、重启恢复、独立 GUID 和 RSS token 写失败测试。
- [x] 实现 `config.py`、`items.py`、`store.py`、`poller.py`、`app.py` 和安全的 HTTP 获取模块。
- [x] 跑测试确认首次出刊、304 和成功发布的回复符合规格。

## Task 2 — Actions

- [x] 用真实 action 及本地 HTTP 响应样本覆盖 Google Decisions、全文、CPA 摘要、跳过和失败放行。
- [x] 实现 action 模块自动发现、按顺序执行与 SQLite 检查点。接通三个 action。
- [x] 跑测试确认动作被跳过或恢复时不会重复收费。

## Task 3 — 交付

- [x] 加入项目依赖、Docker Compose、配置示例和使用说明。
- [x] 运行完整测试、静态检查和 HTTP 烟测。部署试读依赖真实源、部署主机与 API 凭据。

## 验证记录

- 在锁定依赖环境中运行 13 个测试，全部通过，Ruff 检查与格式检查通过。覆盖 Atom 字面文本、条件请求与重启、SQLite 故障隔离、无日期条目排序、筛选误差处理和全文到摘要的动作顺序。
- 通过受管代理取得三个公共源的真实响应快照，验证合并后输出 50 条、稳定 GUID、订阅 token 和条件请求。
- Docker 镜像构建成功。以 UID 10001 启动容器，验证了配置挂载、SQLite 卷写入和 RSS 出刊。
- 凭据尚未配置。Gemini 与 CPA 的请求、响应及故障路径通过 HTTP 测试替身验证。目标主机的实时拉取、模型调用及 Folo 试读还依赖部署和实际凭据。
