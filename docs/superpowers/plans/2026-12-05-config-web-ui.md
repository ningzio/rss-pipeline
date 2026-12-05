# Configuration Web UI Implementation Plan

**目标**　在 FastAPI 的 `/admin` 读取、校验和保存 workflow 配置。

**设计**　单页 YAML 编辑器保留编辑后的原文和注释。通过已存在的 Pydantic 配置约束校验。文件原子写入，编辑基于 ETag，保存后由重启加载新的配置。管理令牌来自 `RSS_PIPELINE_ADMIN_TOKEN`。配置接口使用 `Authorization: Bearer`。

**部署**　Compose 的只读挂载提供初始 YAML。第一次网页保存写入已有持久卷内的 `/app/data/config.yaml`，之后优先使用它。直接运行时可编辑原配置所在目录中的文件。

**技术栈**　FastAPI、PyYAML、Pydantic、HTML、CSS 和原生 JavaScript。

## 验收

- [x] 新增 HTTP 测试，覆盖从文件载入、拒绝未授权读写、无效 YAML、缺失或过期版本及原子写入失败。
- [x] 在配置模块复用解析，实现持久化，并接入 FastAPI 的 GET、校验、PUT 和静态页面。
- [x] 按移动端和桌面端验证登录、编辑、错误、保存和读取，同时验证重启加载已保存的新配置。
- [x] 验证 Python 包包含 UI 文件，运行全部测试、Ruff 和 Docker 启动检查。

## 验证记录

- 24 项自动测试通过。独立审查发现的 YAML 时间戳校验和静态 HTML 路由问题已修复，并有回归测试。
- Chromium 检查了管理令牌、校验、保存、过期编辑提示、移动端布局和 CRLF 保留。
- Docker 启动检查验证了静态资源打包、只读初始配置、非 root 用户写入持久卷以及重启后应用设置。
