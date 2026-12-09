# DeepSeek Harness 运维插件

这个目录是普通 ESM Cordis 插件，通过 `--profile sdk-minimal --patch ...` 加载。无需改 Harness 源码，无单独实现的 ReAct 循环。

- `index.mjs`：注册工具、按任务设置工具白名单、连接内部工单 API，提供仅宿主可访问的持久化历史/取消接口。
- `skills/rca/SKILL.md`：日志、同一 trace 的跨服务信息、错误前后文、证据约束和不足时退出。
- `skills/routing/SKILL.md`：职责、历史案例、值班候选、拒绝路由和人工交接边界。
- `tool-schemas.json`：由 `python -m ops.tool_contract` 生成，测试保证与后端报告模型相同。
- `ops/harness.py`：使用官方 Python SDK 启动，绑定一个业务任务，投影实际 step/tool 事件并处理取消与恢复。

`OPS_BINDING_FILE` 由宿主生成，包含 task/session/run 身份、允许的工具和随机本机控制口令，权限为 0600。worker 凭据只从进程环境读取，不放进模型参数。数据工具使用 task_id 绑定租户、环境、时间窗与查询预算，模型不能选择任意租户或 URL。

技能通过 `load_ops_skill` 读取。该插件不开放任意文件、shell、浏览器、子 Agent 或管理工具；即使基础 profile 后来新增工具，per-agent allowlist 与执行 guard 仍生效。

每个 Harness step 包含上下文组装、模型请求和相应工具执行。公开进度保留调查摘要和可核查证据，不将隐藏思维链作为产品字段。历史读取使用 `sessionPersistence.open(..., 'read')` 和分页 `read`，没有同步扫描整个 Session 的接口。

验证版本为 Python SDK/配套 runtime `0.2.3a3`。真实 provider 请求在自动测试中由本机 Messages 协议测试服务替代；Harness、插件加载、Agent Loop、工具执行、Session 持久化、HTTP API 和 PostgreSQL 均实际运行。
