# 翻译前置与 artifact 标签完成报告

日期：2026-12-06。工作分支：`feature-translation-lead`，基于任务开始时的 `main`（`921185f`）。

## 修改文件与行为

- `rss_pipeline/actions/ai_translate.py`：bilingual 翻译产物改为 `position=lead`，同步参数说明；replace 分支保持原样，不增加 artifact。
- `rss_pipeline/app.py`：用 `ARTIFACT_LABELS` 统一映射 `summary → AI 摘要`、`translation → AI 翻译`。两者均使用原来的 `<p><strong>标签</strong></p>`，块间沿用 `<hr>`。未知 kind 原样渲染、不带标签；以后新增标签只需扩展映射。现有稳定合并顺序不变：lead（产出顺序）→ 正文 → trail。
- `rss_pipeline/store.py`：增加自动翻译 position 数据迁移，复用现有 SQLite 备份方法。
- `tests/test_ai_translate.py`：更新直接动作输出、两种 LiteLLM 协议及重启恢复的 position 断言；继续覆盖 replace 原有语义。
- `tests/test_artifacts.py`：更新摘要→翻译→正文的完整 HTML，增加翻译→摘要的反向动作链顺序测试，以及 summary/translation/未知 kind × text/html × lead/trail 的标签与转义回归。
- `tests/test_translation_migration.py`：新增迁移回归，覆盖 published/pending/dropped 状态、多份译文、已前置译文、其他 kind、无 artifacts 的历史条目、额外 JSON 字段、队列状态、来源校验器、审计记录、WAL 备份、重复启动、备份失败和事务失败重试。
- `tests/fixture_artifacts.py`：更新真实 HTTP 夹具的新条目顺序与 position 检查。
- `tests/fixture_translation_lead.py`：新增可重复运行的 staging 夹具，验证新条目以及旧条目的启动自动迁移和第二次启动。
- `README.md`：记录翻译前置、标签映射和存量迁移规则。
- `REPORT.md`：覆盖为本次报告。

## 迁移触发、备份与幂等

应用启动创建 workflow store 时，通过 `Database.__init__` 自动调用 `_migrate_translation_lead()`；既有 schema 升级先提交，再执行此次数据迁移。

迁移只选取 `kind=translation` 且 `position=trail` 的产物，将 position 改为 lead。范围包括 `entries.item.artifacts`（含待处理检查点）及 `action_runs.artifacts`，两者在同一事务中更新。数组顺序、正文、摘要、其他 kind、动作来源与序号、其余 JSON 字段和队列状态均保留，不重新运行 AI。

任何数据改写前，使用现有 SQLite backup API 创建 `<数据库名>.pre-translation-lead.bak`；备份包含已提交 WAL，权限为 `0600`，已有备份不覆盖。备份失败时不开始数据改写；后续更新失败时整笔事务回滚，可在下次启动重试。

以旧 position 作为迁移完成条件：迁移后不再匹配旧产物，重复启动不改写记录、不重新创建或覆盖备份。无旧译文的新库同样不生成迁移备份。测试通过 `PRAGMA data_version`、全表快照、备份原始字节/mtime/inode 验证重复初始化无副作用。

## 测试结果

- `.venv/bin/pytest -q`：**290 passed，1 failed**。唯一失败为任务指定的已知 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`；保留该测试及 TTL 行为，未修复或规避。
- `.venv/bin/ruff check rss_pipeline tests`：**通过**。
- `git diff --check`：**通过**。
- 摘要/翻译定向回归：**63 passed**；迁移专项：**7 passed**。
- 本地及 staging 均运行 `tests/fixture_translation_lead.py`：通过。

全量测试输出：`/home/ubuntu/agent/ux/translation-lead/pytest.txt`。
Ruff 输出：`/home/ubuntu/agent/ux/translation-lead/ruff.txt`。

## Staging 验证与输出样本

在现有 `staging-rss-pipeline-1` 容器中，将候选代码复制到 `/tmp/translation-lead-verify/`，通过 `PYTHONPATH` 加载本分支代码，确认 app/store 模块实际来自该目录。夹具启动独立的 loopback uvicorn 实例，通过真实 HTTP 读取 feed，使用临时 SQLite、假源和固定 AI 响应；没有外部模型请求，也没有改写现有 staging 配置、长期数据或生产资源。

执行方式：

```sh
PYTHONPATH=/tmp/translation-lead-verify python \
  /tmp/translation-lead-verify/tests/fixture_translation_lead.py \
  --output /tmp/translation-lead-verify/evidence
```

- 新条目：首次抓取按原有语义直接发布；第二次抓取经过摘要与 bilingual 翻译。两份产物均为 lead，正文/源摘要保留，RSS description 与 content:encoded 均为「AI 摘要 → AI 翻译 → 原文」；普通请求返回 200，弱 ETag 条件请求返回 304。
- 旧条目：先在独立夹具库中构造 translation=trail 的已发布条目和动作记录；随后只通过应用启动触发迁移，HTTP feed 返回 200，position 自动变为 lead，带两种标签，迁移 AI 调用数为 0。
- 连续启动两次：第二次条目内容与第一次一致；原备份仍保存 trail，权限为 0600，SHA-256 和 mtime 均不变。两份 feed 的条目 XML 一致；channel link 含每次夹具随机分配的端口。

保存到宿主机的证据目录：`/home/ubuntu/agent/ux/translation-lead/`。

- `staging-verification.txt`：staging 夹具执行输出、两次启动、备份权限/哈希/mtime、AI 调用数及渲染 HTML。
- `new-items/feed.xml`、`new-items/description.html`、`new-items/evidence.json`：新条目 feed、最终 HTML、产物、动作记录与 AI 输入。
- `migration/startup-1-feed.xml`、`migration/startup-2-feed.xml`：两次启动的旧条目输出。
- `migration/description.html`、`migration/evidence.json`：迁移后的 HTML、迁移前后条目/审计数据及幂等证据。

本次使用输出样本验证，无管理 UI 或静态资源改动，因此没有新增 UI 截图。弱 ETag 归一化、配置保存热生效和 `--proxy-headers` 均保留。
