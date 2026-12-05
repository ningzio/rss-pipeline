本次按 `/home/ubuntu/agent/ux/brief-litellm.md` 完成 AI 配置重做，工作分支为 `feature-litellm`，起点为派发时最新 `origin/main`（`0e7d398`）。修改集中在 AI 配置、动作引用、迁移、管理界面及其文档和测试。

配置已改为 `ai.providers`，动作使用 `ai_config: {provider, model}`，保存时校验提供商、模型目录及引用。对话摘要统一使用懒加载的 LiteLLM `acompletion`；OpenAI Responses 协议使用 `aresponses`；筛选使用进程内 `adecisions` 的 predicate 概率与原 threshold 比较。原来直连 Gemini Decisions 的 HTTP 调用已删除。依赖下限为 `litellm>=1.111.0`，`uv.lock` 锁定 `1.112.2`；接口格式按 [LiteLLM Decisions 文档](https://docs.litellm.ai/docs/decisions) 核对。

迁移实况：

- 加载旧 `ai.configs` 时自动迁移。OpenAI-compatible 配置转为 custom/openai-chat，保留端点和旧模型；Gemini Decisions 转为 builtin/google，模型为 `gemini-decision-1`。旧动作引用改为提供商和模型，规则、阈值及动作顺序保留，旧结构字段删除。
- 写入新配置前，按现有原子写机制备份原始配置字节至 `config.yaml.<摘要>.ai-configs.bak`，权限 `0600`。更早的 v1 配置直接转换到新结构，保留 `.v1.bak` 备份规则。重复加载不再迁移。
- 选择“解析支持旧引用名”的方案：迁移后用 `legacy_api_key_env` 保存原密钥引用名，只存名字，不存密钥。依次检查派生名、旧引用名、内置目录环境变量名；每个名字优先密钥库，再回退环境变量。新密钥写入派生名，例如 `cpa-main` → `CPA_MAIN_API_KEY`。因此原来仅存在于密钥库或环境中的旧密钥仍可使用，无需用户重新录入。
- 不符合新 ID 规则的旧 ID 会规范化并避开派生密钥名冲突，必要时保留 `legacy_id`。SQLite 中已有的字符串配置引用及 v1 队列模型参数仍可解析。
- `tech-news-cn` 测试夹具包含 `cpa-main` 和 `gemini-decision`，验证迁移、旧密钥库密钥、环境变量密钥、旧队列引用、继续生成摘要和概率筛选。验证使用夹具，未修改生产配置，也未发送真实付费模型请求。

内置目录如下：

| ID | 显示名 | LiteLLM 前缀 | 环境变量 |
| --- | --- | --- | --- |
| openai | OpenAI | openai/ | OPENAI_API_KEY |
| anthropic | Anthropic | anthropic/ | ANTHROPIC_API_KEY |
| google | Google Gemini | gemini/ | GEMINI_API_KEY |
| deepseek | DeepSeek | deepseek/ | DEEPSEEK_API_KEY |
| kimi | Kimi | moonshot/ | MOONSHOT_API_KEY |
| openrouter | OpenRouter | openrouter/ | OPENROUTER_API_KEY |
| xai | xAI | xai/ | XAI_API_KEY |
| mistral | Mistral | mistral/ | MISTRAL_API_KEY |
| bedrock | Amazon Bedrock | bedrock/ | AWS_BEARER_TOKEN_BEDROCK |

目录同时声明默认地址、协议和模型拉取方式。没有硬编码默认模型，因此界面不显示“恢复默认模型”；Bedrock 拉取返回手动添加提示。

管理界面提供内置/自定义两个添加页签、来源标记、密钥状态点、编辑/删除、四种自定义协议、模型搜索/全选/勾选、手动模型行及动作的提供商/模型联动下拉。密码只写不回显，留空不修改，配置草稿不包含密码。保存前先通过现有密钥 API 暂存提供商密钥（携带配置版本并延迟应用），再保存配置并一起热应用，避免新工作流先于密钥启动。原有单独写密钥的立即应用行为保留。

`POST /admin/api/ai/models` 使用管理令牌鉴权，支持已保存的 provider_id 或草稿及一次性密钥，返回 `[{id, name}]`。实现 OpenAI 兼容、Gemini、Anthropic 三类解析，支持 Gemini/Anthropic 分页，HTTP 请求及整体操作均限制 15 秒；超时、远端错误、无效响应均返回明确且不泄露密钥的提示。一次性密钥不落盘。

验证结果：

- `.venv/bin/pytest -q -o cache_dir=.venv/pytest-cache`：**129 passed，1 failed**，耗时 6.20 秒。唯一失败为 brief 已注明的 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`：该测试配置的令牌为 `sample-token`，请求却使用 `<redacted>`，实际返回 404，断言期望 200。保留此已知失败，未修改 feed 输出或令牌逻辑。另有两条依赖库警告。
- 新增及更新测试覆盖新结构校验、JSON/YAML 保存和热应用、迁移与备份、密钥回退、旧队列、模型拉取与错误、LiteLLM chat/Responses/Decisions 三路打桩、摘要写入、阈值边界、失败放行及避免重复调用。
- `.venv/bin/ruff check rss_pipeline tests`：通过。
- `.venv/bin/uv lock --check`：通过。
- `git diff --check`：通过。
- Chromium 浏览器验证：内置及自定义提供商创建、密码保存与状态点、模型获取/搜索/全选、手动模型、动作联动、密钥先于配置保存、桌面 1280×960 和手机 390×844 布局均通过，无 JavaScript 错误。

交付包含更新的 `README.md`、`.env.example`、`config.example.yaml` 和本报告。提交和推送目标为 `origin/feature-litellm`，不合并 main。
