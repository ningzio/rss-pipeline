# T-12：ai_translate 同语言检测跳过

分支：`agent/T-12`。默认关闭，不改变旧工作流的翻译调用、正文或 artifact 行为。

## 实现

- 新增 `skip_if_same_language`（默认 `false`）、`detection_ai_config`（可选 `{provider, model}` 引用）和 `detection_max_input_chars`（默认 2200，范围 1–50000）。检测模型未配置时沿用翻译提供商及模型；独立引用校验注册目录及对话能力，配置只保存引用。
- 使用现有 LiteLLM Chat / Responses 通路进行一次小型检测：标题最多 300 字，正文纯文本只取指定长度，不读取 artifacts；输出最多 256 token。提示要求以正文主语言为准，中英混排取主导语言，忽略代码及专有名词，标题仅供参考；识别语言名称、代码及中文简繁目标。
- 检测要求结构化语言标签及明确的目标语言匹配判断；空正文、无主导语言、`und` / `mul` / `zxx` 等未知标签、无效 JSON 或非布尔判断都不会触发跳过。检测失败及超时继续翻译，异常只记录类型，不保存可能含密钥的错误文本。SDK 与外层等待均限 10 秒；翻译调用保持 60 秒。
- `replace`、`bilingual` 均在同语言时跳过整个翻译动作，标题、正文、摘要及现有 artifacts 原样通过，不调用翻译模型、不新增 translation artifact，并继续动作链。
- 检测结果先写入条目 JSON 的内部 `action_state`，不改数据库 schema、配置文件或展示内容，不新增 artifact。缓存按条目及目标语言保存，包括失败和不确定结果；重跑、重启和切换检测模型均复用。同一条目配置不同目标语言时分别缓存比较结果。
- 新增动作 outcome `skipped`；运行记录包含 `translation_status`、`detected_language`、原因、检测模型及缓存标记，日志也记录跳过及检出语言。翻译后续失败仍保留检测检查点和诊断。
- 管理表单开启开关后显示检测提供商/模型联动选择及采样长度，支持沿用翻译模型，关闭再开启保留选择。引用保护涵盖检测提供商及模型；单独更新检测提供商或密钥会热重建受影响工作流。运行记录与流程明细显示中文原因，流程节点显示跳过数量。
- 更新管理脚本资源版本为 `20261206.6`，保留 `Cache-Control: no-store`。README 补充默认行为、配置示例、缓存语义和检测局限。

## 验证结果

- `.venv/bin/pytest -q`：**335 passed，1 failed**，20.25 秒。比任务基线新增 45 个通过用例。唯一失败是简报指定的既有 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`；未修改或绕过它。
- `.venv/bin/ruff check rss_pipeline tests`：**通过**。
- `git diff --check`：**通过**。
- 新增 `tests/test_translate_language.py`：**44 个用例通过**，覆盖两种翻译模式、中文/英文、默认关闭、自选及默认检测模型、Chat / Responses 协议、截断及摘要回退、空正文、实际 asyncio 截止、失败/超时/不确定及畸形返回、引用校验、缓存落盘、失败重跑、重启复用及后续动作继续执行。测试明确断言中文不调用翻译模型、不新增翻译 artifact；在模拟中断的翻译调用内部读取 SQLite，验证检测已提前落盘。
- `tests/test_admin.py` 新增检测提供商地址及密钥热更新用例：**通过**；翻译 schema 旧测试更新默认参数断言。
- 实际 Chromium **159.0.8154.6**：本地开启检测 2/2、本地默认关闭 2/2、staging 开启检测 2/2，桌面 **1440×1100** 和手机 **390×844**。覆盖模型联动、开关往返、保存热生效、中文跳过及英文翻译、超时/不确定回退、RSS 内容、运行记录、流程明细和重复轮询不增加调用；全部无 JavaScript / console 错误、无外部请求、无页面横向溢出。已目视检查手机表单和桌面运行明细截图。

## Staging 隔离与证据

在现有 `staging-rss-pipeline-1` 容器的 `/tmp/rss-translate-language-AOdpNq/` 放置候选代码，以该目录为 `PYTHONPATH` 启动独立夹具实例，最终验证使用独立端口 18093 和 `state-final/` 下的临时配置、SQLite、夹具密钥。

夹具覆盖中文、英文长文、检测超时及检测不确定条目。沿用真实 `AIClients` 构建及解析请求，仅替换 LiteLLM SDK 传输和源抓取；没有调用真实模型服务，因此不声称验证真实模型识别准确率。通过 HTTP 比较 staging 提供的四个管理脚本与工作区文件逐字节一致，并核对 `no-store`。额外夹具进程均已停止，未重启或替换现有 staging 服务，未读取或修改生产配置及数据。

证据目录：`/home/ubuntu/.agent-todo/worktrees/rss-pipeline/T-12/.venv/language-check/`（不提交生成文件）。

- `pytest.txt`、`ruff.txt`：最终全量测试及静态检查结果。
- `local/`：开启检测的桌面/手机表单、流程及运行记录截图、保存配置、RSS、运行详情及调用次数。
- `disabled/`：关闭检测的兼容回归结果。
- `staging-final/`、`staging-browser.txt`、`staging-server.log`、`staging-assets.json`：staging 最终浏览器结果、截图、运行记录、日志及资源 SHA-256。

## 限制

语言识别依赖所选模型及正文开头片段，无法保证识别全文后部的语言变化。缓存包含失败和不确定结果，因此重跑同一条目会继续执行翻译而不重新检测；不同目标语言单独判断。源首次成功抓取绕过动作链的原有行为保持不变。

分支交由维护者审查、合并和部署；本次不合并 `main`、不部署生产。
