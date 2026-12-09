# 运维工单后端运行与接口

更新时间：2026-12-10。实现对应[完整设计](ops-ticket-system-design.md)。后端包含 Harness 插件、skill、工具、部署配置和测试；配套[工单前端](ops-frontend.md)已通过同源网关接入。

## 1. 已实现的业务链路

```mermaid
flowchart LR
  A[告警] --> B[公共 Ops API]
  B --> C[确定性分级、服务归属与主备值班]
  C --> D[(PostgreSQL 工单与任务)]
  D --> E[P0 专用通知进程]
  D --> F[专用升级计时进程]
  D --> G[AI 进程领取任务]
  G --> H[DeepSeek Harness SDK 与原生 Agent Loop]
  H --> I[Ops 插件与 Skills]
  I --> J[独立 Agent API]
  J --> D
  D --> K[处理人接纳或拒绝并改写]
```

核心规则：

- 来源明确标为 P0–P3 时保留该优先级下限；其他 severity 按可配置映射转换。生产核心服务广泛受影响，或生产 critical 且影响未知，确定性提升到 P0。规则只能保守提升，人工降级需要权限与原因。
- 路由顺序：优先路由规则 → 服务归属 → 当前主班 → 备班 → 全局分诊团队 → 有效应急操作员。相同优先序规则指向不同团队时进入分诊。全部配置失效则明确显示未分派，生成配置故障通知，绝不显示虚构负责人。
- 分配、通知被平台接收、实际送达、人工确认是不同状态。无人确认由独立计时器升级；被升级通知点名的人可调用 `claim-escalation` 接管，版本冲突保证只有一人成功。已接单工单需要接收方确认交接后才变更主责。
- 每条 AI 根因假设必须引用本任务捕获的实际日志行。trace_id 贯穿不同服务与接口；关键错误同时读取同服务、同实例、同日志流的前后记录，包括其他请求和无 trace 的记录。多行堆栈按原记录内行号保留。
- 接纳 AI 结果生成正式结论版本；拒绝可同时提交人工根因与处理方式，也可之后单独填写。原报告、拒绝原因、人工版本均保留。新 AI 报告不会覆盖人工结论；审阅和刷新不会触发新分析。
- 初次建单在同一短事务登记 RCA 任务；规则缺失时另登记 routing 任务。模型调用、通知 HTTP 和进度等待都在事务外执行。

## 2. 启动

### Docker Compose

`compose.ops.yaml` 仅部署工单前端、API、后台进程和 PostgreSQL；任务队列直接持久化在工单数据库中。

```sh
cp config/ops.env.example .env.ops
# 编辑 .env.ops：配置访问令牌、数据库密码、通知接收端。
docker compose --env-file .env.ops -f compose.ops.yaml up --build -d
```

如果当前 Docker 未安装 Compose 插件，使用等价的 `docker-compose` 命令。

工单前端默认 `http://127.0.0.1:8112/#/ops`，`OPS_WEB_PORT` 可调整端口。公共 API 默认 `http://127.0.0.1:8110`，Swagger 为 `/docs`，OpenAPI 为 `/openapi.json`。`/api/ops/health` 不依赖 AI 或通知渠道的可用性。Compose 分别启动：

| 进程 | 职责 |
|---|---|
| ops-web | 构建 React 前端并通过同源网关转发公共 Ops API；使用服务端 OPS_WEB_TOKEN 提供工作台身份，不持有模型密钥 |
| ops-migrate | 首次建表及重复启动检查，成功后其他进程启动 |
| ops-api | 公共工单接口，不接收内部 Agent 路由 |
| ops-agent-api | 只接收内部 Agent 路由，独立 HTTP 线程池，最多 3 个 DB 连接 |
| ops-notify-p0 / standard | 独立通知队列、并发与进程 |
| ops-escalate-p0 / standard | 独立持久化升级计时，不等待通知 HTTP |
| ops-ai | 可选 AI 进程；每进程一次运行一个真实 Harness 任务 |

在 `.env.ops` 配置 `DEEPSEEK_API_KEY` 后，先验证真实生成，再启用 AI。默认使用官方 `deepseek-flash` 和 Messages 接口 `https://api.deepseek.com/anthropic`：

```sh
.venv/bin/python -m pip install -r requirements-ai.txt
.venv/bin/python -m ops.model_check --env-file .env.ops
docker compose --env-file .env.ops -f compose.ops.yaml --profile ai up --build -d
```

`model_check` 读取该文件而不执行 shell，核对官方模型列表，再实际调用模型生成一个短回复；只输出模型、端点、usage 和回复，不输出凭据。它会产生少量真实推理费用。模型或端点错误、凭据失效、无生成内容会直接失败。AI worker 启动时也检查 key、模型名与 HTTPS 端点配置；不在 P0 接入路径调用模型探活。

当前工作区已写入私有 `.env.ops`，权限为 `0600`，Git 和 Docker 构建上下文均排除该文件；不要用上面的 `cp` 命令覆盖已有配置。仓库只提供无密钥模板。模型命名和端点依据 [DeepSeek 官方说明](https://api-docs.deepseek.com/quick_start/pricing/)及 [Messages 协议说明](https://api-docs.deepseek.com/guides/anthropic_api/)。

AI 使用固定版本 `deepseek-harness-sdk==0.2.3a3` 及其匹配的官方运行时，不直接运行开发机上可能有未提交修改的 Harness checkout。任务目录保存在 `ops-harness` 卷；不能为恢复任务复制一个新的 Session 存储目录。模型、真实通知服务的凭据不随代码提供。

### 本机 Python

Python 3.12，PostgreSQL 16 及以上，macOS/Linux。可先只运行公共功能：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export OPS_DATABASE_URL='postgresql://USER:PASSWORD@127.0.0.1:5432/ops'
export OPS_API_TOKENS='{"YOUR_ADMIN_TOKEN_AT_LEAST_16_CHARS":{"tenant":"demo","actor":"admin","roles":["admin"]}}'
export OPS_WORKER_TOKEN='YOUR_WORKER_TOKEN_AT_LEAST_16_CHARS'
.venv/bin/python -m services.ops_worker migrate
OPS_API_MODE=public .venv/bin/python -m uvicorn services.ops_api:app --port 8110
```

在独立终端运行 Agent API、通知、升级和 AI 进程。通知变量见下一节。

```sh
OPS_API_MODE=worker OPS_DB_CONNECTIONS=3 .venv/bin/python -m uvicorn services.ops_api:app --port 8111
.venv/bin/python -m services.ops_worker escalate --lane p0
.venv/bin/python -m services.ops_worker escalate --lane standard
.venv/bin/python -m services.ops_worker notify --lane p0
.venv/bin/python -m services.ops_worker notify --lane standard
.venv/bin/python -m pip install -r requirements-ai.txt
export OPS_API_URL=http://127.0.0.1:8111
export OPS_HARNESS_ROOT="$PWD/output/ops-harness"
# 在这个终端配置 DEEPSEEK_API_KEY；可从已保存的私有环境文件加载。
export OPS_AI_MODEL=deepseek-flash
export DEEPSEEK_BASE_URL=https://api.deepseek.com/anthropic
.venv/bin/python -m services.ops_worker ai
```

机器没有 pip 时可使用 `uv pip install --python .venv/bin/python -r requirements-ai.txt`。
工单网关设置 `OPS_API_TARGET=http://可访问的-ops-api:8110`，通过 `/api/ops/*` 转发请求，保留认证、幂等键和 SSE。Docker 跨网络部署时需配置可达服务地址。网关只提供工单 API 与静态页面；健康检查使用 `/api/ops/health`。

专用空租户可以创建演示组织、日志与一条 P0 工单：

```sh
export OPS_DEMO_TOKEN='YOUR_ADMIN_TOKEN_AT_LEAST_16_CHARS'
.venv/bin/python -m ops.demo --url http://127.0.0.1:8110
```

示例脚本发现已有团队便拒绝写入；不覆盖现有组织配置。

## 3. 外部输入与通知接收端

### 告警及日志

`POST /api/ops/alerts` 接收标准化告警，`source + source_event_id` 保证精确去重；同一键不同内容返回冲突。fingerprint 按租户、来源、服务、环境和时间窗口关联。重复告警追加事件，不另起 AI 任务。恢复告警记录为事件，业务关闭仍由人工状态操作完成。

`POST /api/ops/observability/{logs|spans|changes}` 一批最多 100 条，使用 observability 角色。日志字段包括 `source, record_id, service, environment, instance, stream, position, occurred_at, level, text, trace_id, span_id`。具体类型见 OpenAPI。原始记录身份不可复写；重复采集幂等。常见口令和 Authorization 字段在入库前脱敏。

本次实现统一采集协议与数据库查询工具。对接 Elasticsearch、Loki、云日志或 APM 时，由采集侧转换为该协议；没有假定已连接任何真实厂商账户。`position` 是源日志流内记录位置；多行记录再用 `source_record_line` 定位；快照中的 `line` 是快照行号，三者不会混用。

### 通知

配置 `OPS_NOTIFICATION_URL`，可选 `OPS_NOTIFICATION_TOKEN`。接收端负责电话、短信或企业消息的实际投递；每次 HTTP 请求带稳定 `Idempotency-Key`，接收端必须按该键去重。

请求包含 `tenant, notification_id, incident_id, priority, service, environment, summary, operator_id, assignment_version, kind, opened_at`。`operator_id=null` 表示没有有效个人的配置故障/控制台通知，接收端应转到预设控制室。

返回：

```json
{"receipt_id":"provider-operation-id","delivered":true}
```

`delivered=false` 只记平台已接收，不能视作人工接单。HTTP 失败/超时会重试，超过次数记失败；升级计时仍继续。外部接收端未提供幂等能力时，本系统不能保证跨网络只投递一次。

## 4. 接口与权限

认证头为 `Authorization: Bearer ...`。令牌配置决定租户、操作者和角色，模型参数无法指定租户。对变更配置、接单、转派、人工结论与任务控制等写接口传 `Idempotency-Key`；相同键与相同内容返回原结果，相同键不同内容返回 409。

浏览器工作台无需输入令牌：在网关进程配置 `OPS_WEB_TOKEN`，选用上面令牌映射中一个 dispatcher/admin 身份。网关只对工单页面所需的明确读写路径补充该凭据，其他管理、采集及 worker 接口不获得免令牌访问；已有 Authorization 不会被替换。浏览器仅获得身份描述，操作审计归于此固定工作台身份。Compose 的 ops-web 读取此变量；直接 API 的鉴权规则不变。开发 Vite 应代理到该网关而非直接 API。

| 操作 | 接口 |
|---|---|
| 当前已认证身份 | `GET /api/ops/me`，返回 tenant、actor、roles，不返回凭据 |
| 演练注入选项 | `GET /api/ops/injection-options`，返回四级场景、已登记服务与值班环境；需 dispatcher/admin |
| 注入告警与完整日志 | `POST /api/ops/injections`，传 `priority / service / environment` 和 `Idempotency-Key`；短事务内写数据、派单并登记 AI 任务 |
| 最近注入、原始日志与链路 | `GET /api/ops/injections`、`GET /api/ops/injections/{id}`；需 dispatcher/admin，只读 |
| 团队/人员/服务/值班/规则/案例 | `GET /api/ops/catalog/{kind}`、`PUT /api/ops/catalog/{kind}/{id}`；kind 为 teams/operators/services/oncall/policies/cases |
| 配置历史、规则预览 | `GET /api/ops/catalog/{kind}/{id}/history`、`POST /api/ops/policies/preview` |
| 优先级映射、响应期限、兜底、AI 预算 | `GET/PUT /api/ops/settings` |
| 工单列表、详情、事件 | `GET /api/ops/incidents`、`/{id}`、`/{id}/events` |
| 人工确认 | `POST /api/ops/incidents/{id}/acknowledge` |
| 未接单工单直接分派 | `POST /api/ops/incidents/{id}/assignment` |
| 升级接收者接管 | `POST /api/ops/incidents/{id}/claim-escalation`，携带 notification_id 与 expected_version |
| 发起/确认交接 | `POST /api/ops/incidents/{id}/handoffs`、`POST /api/ops/handoffs/{id}/accept` |
| 协作人、优先级、状态 | `POST /api/ops/incidents/{id}/{collaborators|priority|transition}` |
| 人工新分析 | `POST /api/ops/incidents/{id}/ai-tasks`，显式 kind 与下一 revision |
| 查看任务/事件/SSE | `GET /api/ops/ai-tasks/{id}`、`/{id}/events`、`/{id}/stream` |
| 取消/恢复 | `POST /api/ops/ai-tasks/{id}/{cancel|resume}` |
| 查看报告/证据 | `GET /api/ops/reports/{id}`、`GET /api/ops/evidence/{id}` |
| 接纳/拒绝并改写 | `POST /api/ops/reports/{id}/reviews` |
| 单独提交人工结论 | `POST /api/ops/incidents/{id}/conclusions` |
| AI 路由建议、运行指标 | `GET /api/ops/proposals/{id}`、`GET /api/ops/metrics` |

配置 PUT 请求体是 `{"expected_version":0,"value":{...}}`，首次版本为 0。后续请求用当前版本，防止覆盖别人的变更。接单/分派/交接用 `assignment_version`；生命周期等用 `version`；人工结论另有 `conclusion_version`。

角色：admin 管理配置并拥有全部权限；dispatcher 调度、审阅、查看运行指标；responder 处理本人主责工单、接受定向交接或升级；viewer 只读列表；alert 与 observability 用于专用采集令牌。初版租户内读取权限较粗，未接入组织 SSO 或按团队细分数据权限。内部工作进程令牌不等于用户令牌，公网入口不暴露 `/internal/ops/*`。

人工拒绝并改写示例：

```json
{
  "report_version": 1,
  "expected_conclusion_version": 0,
  "decision": "rejected",
  "reason": "已补查数据库日志",
  "root_cause": "已确认长事务占满连接池",
  "handling": "经批准终止阻塞事务，并调整超时配置"
}
```

改写是处理人输入的记录，不代表系统执行了该处理方式。AI 没有 shell 或故障修复执行工具。

## 5. Harness、进度和恢复

插件在 [plugins/dsh-ops-assistant](../plugins/dsh-ops-assistant/README.md)，通过官方 SDK 的 sdk-minimal profile 加载。工作流写在两个 SKILL.md 中；插件提供 `load_ops_skill`，其余工具从内部 API 获取数据和提交受约束结果。发布前需用 `python -m ops.tool_contract` 同步工具 JSON Schema。

任务唯一键是 `(tenant, incident_id, kind, revision)`。领取只做短事务 `FOR UPDATE SKIP LOCKED`，分配 owner 与递增 run_epoch。重复触发不能领取第二次。查询进度、SSE 重连、接纳/拒绝均不入队。

每个任务固定 Session ID 与 request_id。正常分析对应一个业务 turn；Harness 的每个模型调用加工具循环是一个 step。异常中断时原生 turn 会结束/修复，恢复可能添加 continuation turn，但仍归属原业务任务、同一 Session，不重新创建初次分析。

公共进度包含实际任务阶段、step 数、最后事件序号、更新时间和耗时，不生成虚假百分比。工具调用、证据引用和调查摘要可查看；完整原始运行事件保存在受限的 Harness 目录。公开接口不展示隐藏思维链，request/header 等大事件以哈希摘要投影。

恢复步骤：

1. `resume` 拒绝仍有新鲜心跳的活跃任务。失败任务或心跳超过 60 秒的任务可登记 recovering；总时长/step/token/query 预算不重置。
2. 新进程必须取得本任务驱动门闩，以及 Harness 原生 Session 写所有权。驱动门闩仅防止重复启动和绑定文件冲突；Session 事件的写入和恢复由 Harness 负责。误触发同一 run 的第二个线程直接退出，不改变原任务状态。
3. 先读取并 flush 持久化历史。已在 inbox 的输入复用原 message ID 唤醒；中断任务发送受控 continuation。没有持久化会话且已确认没有旧写者时才首次发送。网络结果不明记 delivery_unknown，不把超时解释为“从未执行”。
4. 旧 run_epoch 的工具写入被拒绝。结构化提交另用业务任务键做幂等，返回丢失后不会多写报告。已成功任务不可 resume，重新分析需要明确新增 revision。
5. 旧进程仍持有锁时，任务返回 SESSION_OWNED。应停止旧工作进程、确认退出后再恢复，不删除锁文件、不换目录规避所有权。当前实现为单宿主/共享本地持久卷的模型，不把本地 flock 当作跨主机分布式锁。

总时间预算包含故障停顿；预算耗尽需显式新建 revision。worker 停止后任务与通知留在数据库中。模型/运行时失败不会阻止公共派单或计时进程。

默认任务预算为 180 秒、16 steps、30 次数据查询、131072 个累计 token。token 是每轮输入和输出相加，包含重新发送的上下文，不是单次输出长度或上下文窗口大小；每次生成另外限制为 4096 输出 token。新默认值依据真实多轮日志分析校准，管理员可通过 `/api/ops/settings` 调整；已创建任务的预算快照不会被修改。限额在事件入库及心跳时检查，因此计数可能包含刚完成的一次调用，不是供应商侧精确费用封顶。

## 6. 自动路由和评测

默认只建议。启用自动路由需管理员设置 `auto_route_enabled=true` 并登记已经审核的 `auto_route_evaluation_id`；初版是人工审核报告的配置门禁，不提供伪造的模型置信分数，也不会自动证明报告编号已通过外部审批。

即使开关开启，P0、已接单、人工固定、负责人版本变化、人员失效或不在当前主备排班的情况也不会自动改派。提交时重新检查当前目录、权限、值班及开关版本。

离线评测器和输入/标签隔离样例见 [data/ops-eval](../data/ops-eval/README.md)。路由精度、自动应用覆盖率、证据有效率与人工语义支持率分别计算；没有独立人工评审不宣称因果正确。当前四条合成样例仅用于工程回归，不满足生产自动路由上线门槛。

## 7. 测试与运维边界

见[后端验收记录](ops-backend-acceptance.md)，包含真实 PostgreSQL、实际 Harness、多步工具、恢复、P0 故障注入和网关兼容测试。

真实官方模型已配置并用于端到端验收，详见[真实模型测试记录](ops-live-model-acceptance.md)。测试使用合成工单与日志，不使用生产业务数据。短信/电话服务、生产日志平台与 SSO 仍需配置对应凭据、采集映射和接收端；服务可在 AI 完全未启用时创建、分派、处理和升级工单。上线前按真实告警量、DB/日志规模和通知渠道验证容量及目标时延；本机小样本故障实验不能代替生产容量验收。
