# 筛选默认规则与 AI 优化完成报告

日期：2026-12-06

分支：`feature-prompt-assist`

## 实现内容

- `ai_filter.Params.criteria` 随代码提供中文通用默认值，经现有 `GET /admin/api/schema` 的参数 `default` 暴露。新建动作时将默认值写入真实草稿参数，文本框可直接编辑；已有规则不会被覆盖。
- 筛选规则旁增加「恢复默认」与「AI 优化」。恢复按钮仅在当前正文不同于默认值时启用；优化按钮在空白正文时禁用。恢复和采用均触发现有 input / draft change 流程，保留未保存提示，只有显式保存配置才持久化。
- AI 优化对话框沿用现有提供商/模型弹窗、按钮与表单样式，包含联动下拉、加载状态、只读预览、采用、取消与明确错误。切换模型会清除旧结果；关闭、Escape、取消及请求中取消均不写回。超出目标参数长度限制的结果不能采用。
- 对话框只使用已保存的 AI 注册表，排除明确的专用决策等非对话模型；没有可用模型时提示先配置。筛选动作使用的决策模型与优化正文使用的对话模型分别选择。
- 新接口与 UI 控件不依赖 `ai_filter` 动作名或 `criteria` 参数名。长文本参数可通过 `json_schema_extra={"format": "multiline", "x-prompt-assist": True}` 挂接同一套功能；字符串 `default` 同时支持预填与恢复。浏览器夹具另注册 `fixture_rules.notes` 验证复用。
- 文本生成复用现有 `AIClients._generate`：Chat / Anthropic / Gemini 经 LiteLLM `acompletion`，Responses 经 `aresponses`。未新增代理服务，也不调用 Decisions 来生成正文。
- `admin_page.html` 的 CSS/JS 引用和 `admin.js` 对 `visual.js` 的导入统一升级到 `?v=20261206.5`；保留现有 no-store。README 已补使用说明与接口摘要。

现有模型目录只有 ID 和显示名，没有远端能力元数据；前后端通过 schema 共享同一模型 ID 排除规则，识别 Decisions、embedding、rerank、图片、语音等明确的专用模型族，仅包含被排除模型的提供商不显示。不透明的自定义模型别名仍须由配置者保证支持文本对话；上游不支持或失败会返回明确错误。

## 默认词全文

```text
保留
- 科技领域的重大新闻，包括重要技术突破、行业变化及有实质影响的事件。
- 产品、服务或开源项目的正式发布和重要更新，且包含具体功能、变化或使用信息。
- 有事实、数据、技术细节或清晰论证支撑的实质分析、评测与经验分享。

丢弃
- 与科技资讯无关的日常闲聊、情绪表达或缺乏实质内容的观点。
- 以广告、促销、引流为主，缺少具体技术或产品信息的营销内容。
- 仅转发标题、链接或重复已有说法，没有新增事实、背景或分析的内容。

判定要点
- 结合标题、来源和正文片段，判断内容是否提供具体、可理解的新信息。
- 依据实际内容判断，不因标题夸张、来源知名或提到热门话题就直接保留或丢弃。
- 只有明确符合丢弃条件时才丢弃；信息不足或无法确定时保留。
```

## 接口契约

`POST /admin/api/ai/optimize-prompt`

- 鉴权：现有独立管理令牌，`Authorization: Bearer <管理令牌>`。
- 请求：JSON 对象 `{ "provider": "已保存的提供商 ID", "model": "该提供商中已注册的模型 ID", "text": "筛选规则正文" }`。拒绝额外字段；正文为 1–10000 字且不能全为空白。沿用 1 MiB 请求体上限。
- 成功：HTTP 200，JSON `{ "text": "改写后的规则正文" }`，`Cache-Control: no-store`。不修改配置，不保存密钥，不回传密钥。
- 固定元提示词要求保留原意、原语言、所有判定标准、例外与不确定性处理，只整理表达和结构；明确禁止擅自增删、扩大或缩小标准，要求只输出规则正文，不带解释、代码围栏或前后缀。输入作为待编辑规则传入，和 system instructions 分离。
- 提供商、协议、端点和模型来自服务器已保存注册表。密钥走现有服务端密钥库/环境变量解析优先级，不从浏览器提交或回显。
- SDK 每次请求设置 20 秒超时、零重试，接口另有 20 秒 asyncio 截止时间。空白输出、被截断/拒绝/失败的响应不被当成成功。

| 状态码 | 情况 |
| --- | --- |
| 401 | 未携带管理令牌或令牌错误 |
| 413 | 请求体超过现有 1 MiB 上限 |
| 422 | 请求格式/正文无效，提供商或模型未注册，专用非对话模型，或密钥未配置 |
| 502 | 上游失败、返回空白/无效正文或不完整响应；返回明确中文错误，不透传原始异常或密钥 |
| 503 | 管理功能未启用或当前配置/密钥状态不可用 |
| 504 | SDK 或接口截止时间超时，返回明确的 20 秒超时提示 |

## 自动测试结果

新增 `tests/test_prompt_assist.py`，44 项通过，覆盖默认值/schema 标记、请求与响应形状、四种协议的 LiteLLM 参数、固定元提示词、鉴权、输入校验、注册表引用、非对话模型拒绝、密钥优先级、空白/不完整输出、上游失败及 SDK/接口两层超时。

| 命令 | 结果 |
| --- | --- |
| `.venv/bin/pytest -q tests/test_prompt_assist.py` | **44 passed** |
| `.venv/bin/pytest -q` | **249 passed, 1 failed**，15.84 秒 |
| `.venv/bin/ruff check rss_pipeline tests` | **All checks passed!** |
| `git diff --check` | 通过 |

唯一失败为 AGENTS.md 已注明的 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`；未修改、跳过或追修该测试，其余全部通过。运行另有现有依赖告警和 pytest cache 写权限告警，不影响上述结果。

## 浏览器与隔离验证

使用 `~/agent/browser-venv` 的 Playwright 与真实 Chromium **159.0.8154.6**，分别验证桌面 **1440 × 1100** 与手机 **390 × 844**。服务仅监听回环随机端口，配置/SQLite/密钥状态放在临时夹具目录，feed 抓取和 LiteLLM 的 SDK transport 均打桩；没有真实模型请求、真实密钥或生产数据访问。

```sh
~/agent/browser-venv/bin/python tests/browser_prompt_assist.py
~/agent/browser-venv/bin/python tests/browser_ai_translate.py \
  --artifacts ~/agent/ux/prompt-assist-shots/translation-regression
```

两种宽度均通过：

- 新建动作的真实文本框预填，且验证请求中的草稿 `params.criteria` 已包含完整默认词；重渲染、页签切换后仍保留。
- 空白正文禁用优化；修改正文后恢复可用，恢复后禁用；恢复与采用均只改草稿，保存请求之前磁盘配置保持不变。
- 只列可用于文本生成的模型，混合提供商隐藏其决策/embedding 模型，专用决策与空模型提供商不显示，提供商切换联动模型。
- 加载时禁用生成、模型选择及采用；结果先预览，模型切换清空旧结果，采用后写回正文，显式保存后从接口读回与采用内容一致。
- 取消、关闭、Escape、请求中的取消不覆盖正文；上游失败显示错误且不能采用，超过字段 10000 字上限也不能采用。
- 无可用对话模型的空状态；另一动作/参数通过 schema metadata 直接复用预填、优化、采用和恢复，包括没有 AI 引用且没有可用模型的情况。
- 页面无横向溢出；已人工查看桌面与手机预览图及手机编辑图，无裁切或按钮遮挡。
- `javascript_errors: []`，`external_requests: []`。每个宽度故意触发一次 502 错误夹具，Chromium 对应的预期网络错误单独记录在 `expected_network_errors_from_502_fixture`，未混入 JavaScript 错误统计。

额外运行既有翻译浏览器回归：桌面 replace / 手机 bilingual、联动模型选择、长文完整 HTML 与代码、热应用、运行记录及重复轮询不重复翻译全部通过；无 console 错误或外部请求。

## 验证证据与截图清单

根目录：`~/agent/ux/prompt-assist-shots/`

| 桌面截图 | 手机截图 | 证据 |
| --- | --- | --- |
| `default-1440.png` | `default-390.png` | 新建筛选预填默认词与恢复按钮禁用 |
| `loading-1440.png` | `loading-390.png` | 优化加载及禁用状态 |
| `preview-1440.png` | `preview-390.png` | 优化完成、结果预览、采用/取消 |
| `error-1440.png` | `error-390.png` | 上游失败的可见错误 |
| `adopted-1440.png` | `adopted-390.png` | 采用结果写回草稿 |
| `restored-default-1440.png` | `restored-default-390.png` | 恢复默认及待保存状态 |

- `results.json`：两个宽度的断言结果、Chromium 版本、SDK 调用形状、错误和截图列表。
- `server.log`：本地提示词夹具服务日志。
- `translation-regression/results.json`、`config-{1440,390}.json`、`feed-{1440,390}.xml`、`run-{1440,390}.json`、`server.log`：既有翻译回归证据。
- 翻译回归截图：`translation-regression/editor-1440.png`、`editor-390.png`、`canvas-run-1440.png`、`canvas-run-390.png`（均位于该子目录）。

未合并 main，未执行部署。所有保存/热应用验证均针对一次性本地夹具实例。
