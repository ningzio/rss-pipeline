# T-16：保留上游图片安全宽高

已完成。分支 `agent/T-16`，起点 `74acc81`。上游 HTML 的合法图片宽高现在可贯穿源 feed 清洗、全文提取、翻译、SQLite 持久化和 RSS 发布；阅读端直接使用声明尺寸，在照片尚未加载时预留真实比例。

## 实现

- `items.py::clean_html` 仅为 `img` 放行 `width` / `height`，逐项校验为 **1–32768** 的 ASCII 正整数像素值，前导零规范化为十进制数字。拒绝零、负数、正号、小数、科学记数法、百分比、CSS 单位、空白、Unicode 数字及超大数字串；一边无效时只丢弃该边。缺失尺寸保持缺失。
- 宽高校验通过 nh3 的属性回调完成。原有标签、URL 协议、事件属性、内联样式与脚本过滤继续生效，尺寸属性不会扩散到其他标签。
- 实测 trafilatura 的真实 HTML 输出也会移除宽高。因此 `full_text` 在线程中先记录原始图片的尺寸，提取后按解析为绝对地址的相同 `src` 补回，再经 `clean_html` 统一校验。相同 URL 存在冲突声明时不补回；只补已经被全文提取器保留的图片，不猜测尺寸或匹配其他 URL。
- 明确声明 `lxml>=6,<7`，用于序列化恢复尺寸后的 HTML；它原已是 trafilatura 的依赖，锁文件没有升级或新增已解析的软件包。
- 翻译原有结构校验会保留尺寸。补充 replace / bilingual 保留测试，并验证模型擅改图片高度会使整次翻译失败并保留原文。

## 自动化验证

| 检查 | 结果 |
| --- | --- |
| 修改前 `.venv/bin/pytest -q` | 290 passed，1 个已知 TTL 失败 |
| 修改后 `.venv/bin/pytest -q` | **352 passed，1 个相同已知 TTL 失败** |
| `.venv/bin/pytest -q tests/test_image_dimensions.py tests/test_ai_translate.py` | **94 passed** |
| `.venv/bin/ruff check rss_pipeline tests` | **通过** |
| `git diff --check` | **通过** |
| Chromium 延迟图片检查 | **12 / 12 通过，JavaScript / 控制台错误 0** |

唯一失败始终为仓库已注明的 `tests/test_pipeline.py::test_rss_output_carries_workflow_ttl`（fixture 请求返回 404）。未修改或跳过该用例。

新增覆盖：合法边界与无效格式、超长数字防护、缺失单边尺寸、HTML 实体、清洗幂等性、原有 XSS 过滤、RSS/Atom 的 content 与 summary、真实 trafilatura 提取及同 URL 冲突、两种翻译模式、action_runs 成功记录、重启持久化、RSS `content:encoded`、双语 `description` 与 feed 往返解析，以及首次成功抓取仍绕过 action chain。

## Chromium 实测

`tests/browser_image_dimensions.py` 自动启动临时 FastAPI fixture 实例。数据经过真实 `parse_feed` / `full_text` / 翻译结构处理 / Store / RSS HTTP 路由进入现有 reader，网络与 AI 使用本地 fixture。

Chromium **159.0.8154.6**，桌面 **1440×1000**、手机 **390×844**，浅色/深色，分别检查原始 feed、全文后替换翻译、全文后双语翻译，共 12 组。

每组把图片 HTTP 请求挂住至少 **1000ms**，确认 `loading=lazy`、`complete=false`、`naturalWidth=0`；此时 1200×800 照片已有 3:2 占位。释放本地 JPEG/PNG 请求后核对真实图片比例，并恢复相同滚动位置比较页面。

| 测量 | 桌面 | 手机 |
| --- | --- | --- |
| 照片加载前 / 后 | 778×518.65625 px，尺寸相同 | 301.40625×200.9375 px，尺寸相同 |
| 声明 64×64 的小图加载前 / 后 | 64×64 px | 64×64 px |
| 图片位置与尺寸最大变化 | 0 px | 0 px |
| 后续段落最大位移 | 0 px | 0 px |

小图使用本地现有 180×180 PNG，确认声明的 64×64 显示尺寸不会在解码后被自然尺寸放大。双语条目的两组图片均检查。

提交的[测量摘要](docs/screenshots/T-16-image-dimensions.json)包含全部 12 组结果。完整测量与 6 对同滚动位置截图保存在任务临时目录 `/tmp/T-16-image-dimensions/`，图片不加入仓库。例如：

- 桌面原始正文：[加载中](/tmp/T-16-image-dimensions/T-16-original-1440-light-pending.png)、[加载后](/tmp/T-16-image-dimensions/T-16-original-1440-light-loaded.png)。
- 手机双语正文：[加载中](/tmp/T-16-image-dimensions/T-16-bilingual-390-light-pending.png)、[加载后](/tmp/T-16-image-dimensions/T-16-bilingual-390-light-loaded.png)。
- [完整 JSON](/tmp/T-16-image-dimensions/T-16-image-dimensions.json)。

复现：

```bash
uv sync --frozen
.venv/bin/pytest -q
.venv/bin/ruff check rss_pipeline tests
~/agent/browser-venv/bin/python tests/browser_image_dimensions.py --artifacts /tmp/T-16-image-dimensions
```

脚本也支持 `--base-url`，用于连接相同 fixture 数据的隔离实例。

## 范围与边界

验证实例的配置和 SQLite 均在自动清理的临时目录；没有使用真实密钥、生产配置或生产数据。没有改动 reader/admin 静态资源或资源版本，没有合并 main 或部署。

本次保留上游声明的可信格式，不下载图片来推算尺寸。已经丢失尺寸的历史条目不做回填；无尺寸、无匹配 src 或同 URL 声明冲突的图片仍由既有浏览器自然尺寸行为处理。
