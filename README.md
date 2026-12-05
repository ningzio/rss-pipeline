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
| `CPA_BASE_URL` | 仅首次从 v1 配置升级时使用，迁移到 AI 配置条目的端点 |
| `CPA_API_KEY` | CPA 客户端密钥 |
| `RSS_PIPELINE_ADMIN_TOKEN` | Web UI 管理令牌，与订阅令牌分别生成 |

在 `config.yaml` 选好源，并在 `ai.configs` 设置 CPA 的实际端点和模型 ID 或别名。

```sh
docker compose up --build -d
docker compose logs -f rss-pipeline
```

容器经宿主机的 `127.0.0.1:8089` 提供服务。把 HTTPS 反向代理上的 `/feeds/` 指向这个端口，再把 `https://rss.example.com/feeds/tech-news-cn.xml?token=你的令牌` 加入 Folo。订阅 URL 相当于访问凭据，反向代理日志也应避免存其查询参数。`/healthz` 可检查进程是否响应。

改生效的 YAML 后执行 `docker compose restart rss-pipeline`。改 `.env` 后执行 `docker compose up -d --force-recreate`。状态集中保存在 `rss-data` 卷的 `_pipeline.sqlite3`。在线备份时使用 SQLite 的备份接口，或停容器后备份整个卷。旧版每个 workflow 单独的数据库文件会留在卷中，新版会初始化自己的共享数据库。

如果构建环境经受管代理访问 PyPI，可用 BuildKit 的 `pip_ca` secret 传入该环境的 CA 证书。证书只用于构建时的 pip 请求。

```sh
docker build --secret id=pip_ca,src=/etc/ssl/certs/ca-certificates.crt -t rss-pipeline .
```

## Web UI

在 `.env` 设置独立的 `RSS_PIPELINE_ADMIN_TOKEN`，可用 `openssl rand -hex 32` 生成。首次设置令牌后执行 `docker compose up -d --build`，访问本机的 `http://127.0.0.1:8089/admin` 并用该令牌解锁。经反向代理访问时，为 `/admin` 及其子路径启用 HTTPS 并转发 `Authorization` 请求头。

管理页按领域分为四个页签。

- **工作流**用于编辑轮询间隔、来源和订阅输出。
- **动作链**先选工作流，再添加、排序和配置该工作流的动作。AI 动作只能选用能力匹配的 AI 条目。
- **AI 配置**用于设置端点、模型和密钥变量名。多个动作可以引用同一条目。删除有引用的条目前，需先修改引用。
- **高级**提供脱敏的 YAML 编辑。保留 URL 原位置的脱敏占位符时，服务端会回填现有值。保存时会重新序列化 YAML。

可从 AI 配置页替换密钥。服务器将明文保存在持久卷的 `secrets.json`，文件权限为 `0600`，页面只显示是否设置。运行时优先读取该文件，再回退到环境变量。从管理页保存配置或密钥后立即热应用，无需重启容器；未变更的工作流继续运行并保留缓存输出。热应用失败时保留旧活动配置，页面提示重启后生效，保存响应包含 `applied: false` 和 `apply_error`。

Compose 首次从页面保存后，以 `rss-data` 卷内的 `/app/data/config.yaml` 为准。直接运行 FastAPI 时，编辑器默认写入 `RSS_PIPELINE_CONFIG` 指定的文件，目录需要对服务进程可写。

### 从 v1 升级

首次启动时，服务会备份有效的旧配置到生效配置旁边的 `config.yaml.<摘要>.v1.bak`，再写入 v2 配置。迁移会把原动作中的模型和 `CPA_BASE_URL` 提取为 AI 条目，保留工作流 ID、动作顺序、模型和密钥变量。应用继续使用已有 SQLite 状态。备份文件保留原始配置，权限为 `0600`。

## 处理方式

- 每个源第一次成功读取时，现有条目以原始内容发布。之后的新条目才经过 action。手动调整 action 的参数会应用于之后入队的条目。
- `ai_filter` 直连 Gemini Decisions API。它按标题、来源和正文片段判断是否应该跳过。达到阈值才丢弃，调用失败时继续处理。SQLite 的 `action_runs` 保存判定分数、规则哈希和实际结果。
- `full_text` 只对设置了 `full_text: true` 的源生效。提取不到足够正文时保留 RSS 内容。
- `ai_summary` 经 CPA 生成摘要并加在正文之前。模型调用失败时沿用该动作之前的内容。
- `keep_latest` 只限制 RSS 输出条数，已见 GUID、处理结果和判定记录保留在 SQLite 中。AI 请求若在结果落盘前中断，恢复时跳过该次调用并继续处理。
- 针对私人订阅，服务端只把标题、来源名和文章片段发给判断模型。确认源内容适合发送给你启用的模型服务后再开启 AI action。

Action 模块放在 `rss_pipeline/actions/`，导出一个声明名称、参数 schema、运行函数和 `requires` 能力类型的 `ACTION` 即可注册。无 AI 依赖的动作可以省略 `requires`。

## 本地开发

```sh
uv sync
uv run pytest
uv run ruff check .
```

本地启动前，把部署所用的变量导入 shell，或用已安装 dotenv 支持的启动方式。Uvicorn 运行一个 worker，让每个 workflow 只启动一个轮询任务。

```sh
uv run uvicorn rss_pipeline.app:app --port 8089 --workers 1 --no-access-log
```
