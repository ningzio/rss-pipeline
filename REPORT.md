# Artifacts 实现报告

任务分支：`feature-artifacts`，起点 `f404144`。实现 action 附加产物通道及输出统一 merge，未合并 `main`，未部署，未访问或修改生产配置、数据或密钥。所有运行验证使用临时目录、夹具订阅源和 AI 桩。

## 数据模型与动作契约

- `Item.artifacts: list[Artifact]` 是有序列表，默认独立空列表。旧条目 JSON 缺失该字段时正常读取，不要求改写条目。
- `ArtifactOutput` 包含 `kind`、`position`（`lead` / `trail`）、`format`（`text` / `html`）、`body`；`body` 只存产物数据。文本存原文，不提前 HTML 转义，也不加入标题或分隔线。
- runner 将输出转换为 `Artifact`，统一填写 `action` 和从 0 开始的 `action_index`。这些字段用于来源审计；同一动作出现在不同链位置时各追加一份，不按 kind 覆盖或去重。单个动作也可一次追加多份。
- `ActionResult.artifacts` 表示本次追加的增量。runner 保留完整的既有通道，再按执行顺序追加增量，动作返回的 item 不会覆盖或丢掉此前产物。
- 动作默认收到 `artifacts=[]` 的输入副本。需要消费产物时，必须在 `Action` 上显式声明 `consumes_artifacts=("summary", ...)`，只会收到声明的 kind。产物模型不可变，防止消费者原地改写已有数据。
- `Item.body` 表示当前正文，即 `content`，为空时回退到源条目 `summary`；不包含 artifacts。
- `AGENTS.md` 已补充动作开发规则；`README.md` 已说明行为、扩展契约、恢复与迁移。

## 各动作迁移与消费方复核

| 动作 / 消费方 | 结果 |
| --- | --- |
| `ai_summary` | 只把当前正文转成纯文本作为输入；返回 `summary / lead / text` artifact，不改 `content` 或 `summary`。无正文时保留条目并记录 `empty_article`。 |
| `ai_translate` replace | 仍原子替换标题与当前正文，不产出 translation artifact；既有 artifacts 原样保留。标题翻译、分块、HTML/链接/图片/代码保护和失败处理均保持原语义。 |
| `ai_translate` bilingual | 仍翻译标题；`content` 和 `summary` 均保留原值，全文译文返回为 `translation / trail / html` artifact，不拼接字符串。正文为空时翻译源条目摘要，但不把回退内容写入 `content`。 |
| `ai_filter` | 标题、来源和当前正文摘录作为判定输入。**有意只按正文判断**，不读取 AI 摘要或双语译文；代码注释明确了这一决定。筛选失败继续放行。 |
| `full_text` | 保持既有正文长度判断、提取和替换语义，只改 `content`。runner 保留之前的 artifacts，正文改写不会抹掉附加产物。 |
| RSS/Atom 解析 | 源摘要仍按原规则清理，`content` 缺失时回退源摘要，GUID 生成规则不变；外部 feed 不会注入内部 artifacts。 |
| 摘要 / 翻译的后续输入 | 均读取 `Item.body`。replace 后读取译文，bilingual 后继续读取原文，先前的摘要不会再被翻译或被下一次摘要吸收。 |
| store 的 plan / 缓存 / 恢复 | 入队 plan 仍单独固化；产物随完整 Item JSON 写入检查点，恢复后按原 plan 和 `next_action` 继续，不改用后来保存的动作链。 |
| feed 渲染 | 只在输出时读取完整 artifacts 并组装展示；组装结果不回写任何正文或摘要字段。 |
| 运行记录 API | `run_detail` 对每个 action 返回解码后的 `artifacts` 增量列表；metadata 原语义不变。 |

### `ai_translate` 写入 `summary` 的处理

这里的 `Item.summary` 是源条目摘要 / 正文回退字段，并非 AI summary artifact。旧实现对两种模式都执行 `summary=content`，bilingual 因而把「原文 + 分隔线 + 译文」再次写进摘要字段，继续污染后续输入。

现在 bilingual 完全不改此字段。replace 仍把**单独的替换后正文**同步给 `summary`，以保留既有语义：无 artifacts 的翻译条目仍走旧 RSS description 分支，不能退回旧语言的源摘要。这个同步值不包含任何 artifacts、标题或分隔标记。存在 artifacts 时，渲染以当前正文为主，不让旧源摘要抢占正文，也不使用 `summary` 来保存最终 merge。`full_text` 对源摘要的处理保持原状。

## 落盘、恢复和迁移

- `action_runs` 新增 `artifacts TEXT NOT NULL DEFAULT '[]'`，存本动作输出的完整数据及来源。
- `finish_action` 在同一 SQLite 事务中保存 Item（含全部 artifacts）、推进 `next_action`、清除 `inflight` 并写 action audit。审计插入失败时，产物和游标一起回滚，避免内存成功而持久化不完整。
- 已保存的摘要在后续翻译成功、失败或标记 `interrupted` 后都保留。翻译任一分块失败不会提交部分标题或部分 artifact。失败和中断的动作没有虚构的输出增量。
- 已完成全链但尚未 publish 时中断，恢复只发布现有检查点，不重新调用任何 AI；正常重轮询及重启同样不重复计费或追加。
- 旧库启动前使用 SQLite backup API 保存 `.pre-artifacts.bak`（包含已提交 WAL 页，权限 `0600`），再增加审计字段。原有更早期 action_runs 迁移路径也会创建该字段。迁移自动、幂等，不覆盖首次备份。
- 旧条目 Item JSON 和保存的 plan 不改写；旧审计默认 `[]`。测试确认备份仍是原 schema，原条目字节、plan、validators、审计和外键关系均保留。

## 输出 merge 与存量兼容

含 artifacts 的条目统一按以下顺序组装 HTML，并同时写到 RSS `description` 和 `content:encoded`，使不同阅读器使用一致的完整展示：

1. 所有 lead artifacts，保持链顺序及同一动作内部输出顺序。
2. 当前正文，`content` 为空时回退源摘要。
3. 所有 trail artifacts，保持链顺序及同一动作内部输出顺序。

块之间统一用 `<hr>` 分隔；缺失正文不会产生空白分隔块。summary 的呈现规则集中在渲染层：

```html
<p><strong>AI 摘要</strong></p><p>{HTML 转义后的 body 文本}</p>
```

text 格式转义一次并包裹段落，translation 的 html 格式保留译文 HTML。模型中不存展示标题和分隔线。两个连续摘要按先后顺序输出两块。

**没有 artifacts 的条目保持原有输出路径**：description 仍是 `plain_text(summary or content)`，`content:encoded` 仍为原始 `content`。因此旧正文内已拼死的摘要块、旧双语内容都原样保留，不识别、拆分、迁移或重新处理它们。新来源的首次成功抓取仍直接发布现有条目。

## 测试与验证结果

最终检查：

| 检查 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q` | **267 passed, 1 failed**，16.16 秒；唯一失败为已知的 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`，未修改或追查。 |
| `.venv/bin/ruff check rss_pipeline tests` | **All checks passed**。 |
| `git diff --check` | 通过。 |
| `.venv/bin/python tests/fixture_artifacts.py --output /tmp/rss-artifacts-evidence` | **passed**，真实本地 uvicorn HTTP 实例，stub AI；feed HTTP 200，弱 ETag 条件请求 304。 |

pytest 的 3 个 warning 来自现有环境：FastAPI telemetry 弃用提示、可选 PySocks 缺失提示、root 所有的 pytest cache 不可写。无额外测试失败。

新增 `tests/test_artifacts.py`，共 18 个参数展开后的测试，覆盖：

- summary → translate 的 replace 与 bilingual 两种链路：摘要只渲染一次，且不出现在翻译输入中。
- 两个连续摘要各保留一份，顺序正确，第二个输入不含第一个摘要。
- 通用多产物追加、同一动作重复出现、正文改写后保留产物，以及默认隐藏 / 显式按 kind 消费。
- 保存摘要后重建 Store / Poller，从原计划恢复成功翻译；也覆盖翻译失败、中断和不重复调用。
- 全链已保存但发布前中断的恢复；以及审计写入失败时事务整体回滚。
- filter 与后续摘要只读当前正文，正文为空时使用源摘要，绝不使用 artifact 充当正文。
- lead / 正文 / trail 完整结构、跨位置稳定排序、文本转义、空正文，以及正文优先于旧源摘要。
- 无 artifacts 的旧形态输出不变；数据库迁移、0600 备份、幂等、原 JSON / plan 保留。

按新落点更新的已有测试：

- `tests/test_actions.py::test_filter_timeout_allows_full_text_then_summary_and_repoll_does_not_rebill`：摘要断言移到 artifact，正文继续验证全文与链接。
- `tests/test_actions.py::test_responses_summary_writes_text_and_preserves_article`：检查未转义的纯文本产物和未改动正文；转义改由 merge 测试验证。
- `tests/test_ai_translate.py::test_modes_preserve_html_links_images_and_code`：bilingual 改为验证产物增量及正文 / 源摘要保留；replace 行为不变。
- `tests/test_ai_translate.py::test_litellm_protocols_audit_and_restart_do_not_rebill`：两种协议均验证持久化 translation artifact、来源及不重复调用。
- `tests/test_ai_translate.py::test_translation_uses_current_chain_content_and_summary_uses_translation`：仍验证全文 → replace 翻译 → 译文摘要的输入关系，摘要输出断言移到 artifact。
- `tests/test_ai_providers.py::test_profile_migration_backs_up_resolves_old_keys_and_processes_queued_actions`：旧计划恢复后的摘要断言移到 artifact，并确认正文保持。
- `tests/test_runs.py::test_legacy_migration_is_idempotent_preserves_data_and_secures_backup`：补充旧审计的 artifacts 默认空列表断言。

管理页 HTML、JS、CSS 和交互均未修改，因此无需变更静态资源版本。

## 本地端到端证据

可复现脚本 `tests/fixture_artifacts.py` 启动只监听 loopback 的 uvicorn，状态位于临时目录；AIClients 正常经过 Chat 调用分支，但 LiteLLM transport 被桩替换，没有上游请求。首次抓取发布旧条目且没有 AI 调用，第二次抓取发现新条目并完整执行 `ai_summary → ai_translate(bilingual)`，通过 HTTP 读取最终 feed。脚本结束后关闭实例并清理状态。

最终新条目：

- 标题：`标题`。
- 保存的 `content`：`<p>Read the guide.</p>`，仍是原文。
- 保存的 `summary`：`Source excerpt.`，仍是源摘要。
- `artifacts[0]`：`summary / lead / text`，body 为 `要点：保留 <原文> & 事实。`，来源 `ai_summary`、index 0。
- `artifacts[1]`：`translation / trail / html`，body 为 `<p>阅读指南。</p>`，来源 `ai_translate`、index 1。
- run 状态 `ok`，新条目 1，过滤 0，动作失败 0；两条 action audit 各包含对应产物。

实际 feed 中解析出来的 description（与 `content:encoded` 完全相同）：

```html
<p><strong>AI 摘要</strong></p><p>要点：保留 &lt;原文&gt; &amp; 事实。</p><hr><p>Read the guide.</p><hr><p>阅读指南。</p>
```

AI 桩仅收到 3 次调用：

```json
[
  {"operation": "summary", "input": "Read the guide."},
  {"operation": "translation", "input": "A title"},
  {"operation": "translation", "input": "<p>Read the guide.</p>"}
]
```

证据保存在 `/tmp/rss-artifacts-evidence/feed.xml`、`description.html` 和 `evidence.json`，后者包含 item、完整运行审计、AI 输入以及 HTTP 状态。报告已内嵌核心证据，重新执行脚本可再生成这些文件。
