# AI 验收的受控测试登录

此机制默认关闭，由服务器维护者显式开启。它创建独立的 `usr_reader_ai_acceptance`
阅读账户，只用于公开文章与 AI 总结、翻译验收。它没有管理权限、OAuth 身份或绑定能力，
不能读取其他用户的已读状态、会话、私有订阅及配置。自己的已读状态与会话操作沿用
Reader 的用户隔离规则。AI 产物继续按公开文章共享，费用只记实际发起调用的用户。

## 维护者开启

先在 staging 使用合成文章与 staging 模型密钥。测试身份不改变服务端选择模型的规则，
需按 README 配置 `ai.reader_defaults.summary` 和 `translation`；模型密钥仍由既有
`*_env` 引用从环境或 secret store 获取。凭证与模型密钥都不能提交仓库、写入
前端文件、截图、任务附件或粘贴到普通任务描述。

1. 在服务器受限的终端用 `openssl rand -hex 32` 生成独立的 32 字节随机凭证。
   不要复用管理令牌或模型密钥。仅将它写入服务器 `.env`（`chmod 600 .env`），
   或由部署平台注入环境；应用不会提供读取凭证的 API。`.env.example` 只有空占位符。
2. 设置以下环境变量，截止时间使用 UTC Unix 秒（例如用
   `date -u -d '+2 hours' +%s` 计算，不得超过启动时的未来 24 小时）：

   ```dotenv
   RSS_PIPELINE_TEST_LOGIN_ENABLED=1
   RSS_PIPELINE_TEST_LOGIN_TOKEN=<上一步生成的64位小写十六进制凭证>
   RSS_PIPELINE_TEST_LOGIN_EXPIRES_AT=<本次验收截止时间的Unix秒>
   RSS_PIPELINE_TEST_LOGIN_MAX_CALLS=20
   ```

3. 重新创建应用进程以应用环境：Docker Compose 使用 `docker compose up -d --force-recreate`。
   保持单 uvicorn worker 与 `--proxy-headers`，通过 HTTPS 访问。不要把 `.env` 放进
   网页服务目录。若部署方另有限制，可在反向代理把 `/reader/test-login` 和
   `/reader/api/auth/test-login` 仅开放给验收来源网段；应用本身不信任 IP 作为凭证。
4. 核对启动日志：开启时必须有 `READER TEST ACCESS ENABLED` WARNING，带身份、
   截止时间、配额和每次输入/输出限制，不含凭证。非法配置记录 ERROR 并关闭入口；
   关闭、缺失或已过期配置下两个入口均返回 404。若在生产临时开启，同样必须保留
   该显式 WARNING 与审计；本流程不自动部署或启用生产。

## Cue / Codex 浏览器获得登录态

1. 维护者通过获授权的 secret 注入渠道把**本次短期测试凭证**提供给验收执行器，
   或亲自在该验收浏览器中输入。不得让执行器自行搜索生产 `.env`、管理员令牌或
   真实用户 Cookie。没有获授权的凭证时应请求维护者提供，不能绕过登录墙。
2. 使用单独的浏览器上下文，通过 HTTPS 打开 `https://<staging-host>/reader/test-login`。
   在“测试凭证”密码框输入凭证，点击“登录并返回阅读”。不传 URL token、
   不手工注入 Cookie、不调用内部登录函数。错误凭证返回 401，连续失败会限速至 429。
3. 页面返回 `/reader` 后，`GET /reader/api/auth/session` 应显示
   `user.id=usr_reader_ai_acceptance`、`role=reader`、`admin_authenticated=false`。
   Cookie 为 `HttpOnly; Secure; SameSite=Lax`，有效期取一小时和开启截止时间的较短者。
   测试登录不会替换已登录的正式用户；先退出或使用新上下文。
4. 打开一篇公开文章，实际点击“AI 助手”→“快速总结”，等待完成；关闭面板后点击
   “AI 助手”→“全文翻译”，等待完整译文。保留桌面及手机截图、实际 `/generate` SSE
   响应状态和不含正文/凭证的计量证据。页面载入与打开文章本身不会调用模型。
5. 在另一个无 Cookie 的上下文打开同文并点总结/翻译，应进入登录引导，直接请求
   `/reader/api/ai/generate` 返回 401。已登录测试上下文请求 `/admin/api/config` 与
   `/reader/api/settings/users` 均应返回 403。截图和日志不要包含密码框的填写过程、
   Cookie、请求体凭证、Authorization 或服务器环境内容。
6. 完成后从账户菜单退出，再由维护者关闭机制。测试账号单次只保留一个活动会话，
   新登录会吊销旧会话，避免验收结束后遗留多个浏览器凭据。

## 配额、记账与吊销

- `MAX_CALLS` 是此固定身份在当前数据库内的**终身模型调用次数**上限，默认 20，允许
  1–100。每个模型调用开始前在 SQLite `BEGIN IMMEDIATE` 事务中扣减；不同文章、语言、
  总结/翻译并发也共享此上限。长文翻译的每一块单独扣减；失败与取消也消耗次数。
  不按会话或自然日重置，重新登录、轮换凭证和应用重启均不会补满。
- 每次输入估算不超过 16,000 tokens，输出向供应商显式限制 2,048 tokens；仅服务端
  已配置模型可用，单次最长 60 秒，整次生成仍受原有总超时限制。这里是调用/输入/输出
  上限，并非精确美元预算；成本按既有价格快照记录，缺价时不会伪造成本。
- 缓存命中不调用模型也不扣次数；实时 singleflight 费用归最先发起者。配额耗尽在
  开流前返回 `429 test_ai_quota_exceeded`；分块中耗尽以同名、不可重试的 SSE error
  结束，不存残缺 artifact，已发生的调用仍记入 `ai_usage`。确需追加预算时，维护者
  只能在不超过 100 的范围内提高上限并重建进程；不要删除审计或计量表来重置。
- 关闭：把 `RSS_PIPELINE_TEST_LOGIN_ENABLED=0` 并重建进程。轮换：生成新凭证并重建。
  截止时间自动到期；改变凭证或截止时间会使旧测试会话在下一次鉴权时失效。
  在管理员用户列表停用该身份、用户退出/撤销会话也能吊销。关闭或轮换后，已在
  供应商执行中的单次调用允许按超时收尾，后续翻译块在供应商调用前会再次校验，
  不会因保留旧 Cookie 恢复权限。
- 新表 `reader_test_sessions` 只存会话/凭证绑定哈希；`reader_test_calls` 存扣减的
  request_id/call_index 和时间；`reader_test_audit` 存时间、固定身份、事件名。
  首次迁移写 mode 0600 的 `.pre-reader-test-access.bak`，重复启动不重写。
  `ai_usage` 继续保存模型、token、状态、价格快照与 `user_id`，不存 prompt、正文或凭证。
  可在服务器受限终端只读查询审计：

  ```sql
  SELECT created_at,event,user_id FROM reader_test_audit ORDER BY id;
  SELECT count(*) FROM reader_test_calls WHERE user_id='usr_reader_ai_acceptance';
  SELECT user_id,kind,status,input_tokens,output_tokens,cost_usd
  FROM ai_usage WHERE user_id='usr_reader_ai_acceptance';
  ```

  事件包括 enabled、login_succeeded、login_failed、login_rate_limited、admin_denied、
  session_rejected、model_call_reserved、test_ai_quota_exceeded、logout 等，
  不记录用户提交的 token、自由文本或完整请求。

## 可复跑的隔离浏览器回归

```sh
PYTHONPATH="$PWD" .venv/bin/python tests/browser_reader_test_access.py \
  --artifacts /absolute/path/outside-repository
```

脚本在 loopback 启动临时 staging 实例，运行时生成一次性强随机凭证并通过环境注入，
真实浏览器填写生产测试登录表单，使用真实鉴权、HTTP SSE、SQLite artifact/usage 与配额。
仅 LiteLLM 模型 I/O 使用确定性合成响应，不依赖生产配置、数据或密钥；输出明确标记此边界。
