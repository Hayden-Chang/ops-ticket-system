# 运维工单系统：智能分派与根因分析

面向运维团队的告警处理系统：将告警转为工单，按规则与值班安排分派责任人，使用 DeepSeek Harness 执行 AI 调查，再由处理人确认根因与处理方式。

核心约束：**P0 响应不等待 AI；AI 根因假设必须附具体日志行；正式处理结论由人确认。**

## 1. 功能介绍

### 工单分派

| 功能 | 说明 |
|---|---|
| 告警接入与分级 | 告警去重、关联工单；支持 P0–P3，结合告警级别、服务重要性和影响范围按确定性规则分级。 |
| 自动分派与兜底 | 根据路由规则、服务归属、主备值班分配团队和处理人；未匹配时使用分诊团队或应急人员，配置全部失效则明确标记未分派。 |
| AI 补充路由 | 规则缺失时检索团队与人员职责、历史案例，提出候选及依据。后端复核资格、当前值班和分派版本；自动应用默认关闭，需显式启用并登记评测记录。P0、已接单或人工指定的工单只提供建议。 |
| 通知与响应 | 分别记录通知接收、送达和人工确认；超时未确认自动升级。支持接单、升级接管及确认交接。 |

### AI 分析

- **自动启动**：创建工单时登记根因分析任务，由常驻 AI Worker 异步领取，处理人可同时接单和处置故障。
- **关联调查**：按同一 `trace_id` 追踪跨服务、跨接口调用，读取错误位置及同服务、同实例、同日志流的前后记录，结合近期变更和历史案例分析。
- **日志证据**：每条根因假设必须引用本次调查捕获的日志快照与具体行。证据不足时明确列出信息缺口，不生成无依据的根因。
- **过程可见**：工单处理状态与 AI 状态独立展示；按 Turn / Step 查看调查摘要、工具参数、返回结果、耗时和用量，支持停止、恢复与显式重新分析。

### 人工处理与演练

- **接纳与改写**：接纳 AI 报告生成正式结论；不接纳时可填写人工根因与处理方式。原报告、审阅记录和结论版本均保留，新分析不会覆盖人工结论。
- **演练注入**：前端可注入 P0–P3 合成告警，附带跨服务链路、错误前后日志和变更记录，走实际分派与模型分析流程；不同演练的数据隔离。

## 2. 软件架构

### 整体架构

```mermaid
flowchart LR
    UI[React 工作台] --> GW[同源 HTTP 网关]
    GW --> API[公共 Ops API]
    Alert[告警与观测数据] --> API
    API -->|工单、分派、任务| DB[(PostgreSQL)]
    Notify[通知 Worker：P0 / 普通] -->|领取通知| DB
    Escalate[升级 Worker：P0 / 普通] -->|检查确认期限| DB
    AI[常驻 AI Worker] -->|领取任务、记录进度| Internal[内部 Agent API]
    Internal --> DB
    AI --> Harness[DeepSeek Harness Agent Loop]
    Harness --> Model[DeepSeek 模型]
    Harness --> Plugin[Ops 插件：Skills 与 Tools]
    Plugin -->|检索数据、提交结果| Internal
    Harness --> Session[(持久化 Session)]
```

| 组件 | 技术与职责 | 代码入口 |
|---|---|---|
| 前端 | React、TypeScript、Vite；工单列表、分析详情、证据查看、人工审阅和演练注入 | `web/src/ops/` |
| 网关 | FastAPI；提供静态页面和同源 API 转发，模型密钥不进入前端 | `services/gateway.py` |
| 工单服务 | Python、FastAPI、PostgreSQL；分级、分派、权限、证据校验、结论版本与审计 | `services/ops_api.py`、`ops/` |
| 后台进程 | 同一入口按角色启动 AI、通知或升级 Worker；各进程独立消费持久化任务 | `services/ops_worker.py` |
| AI 宿主 | 官方 `deepseek-harness-sdk`；启动运行时、绑定任务、投影事件、处理停止与恢复 | `ops/harness.py` |
| 领域插件 | 注册受控工具并加载路由、根因分析 Skill，复用 Harness 原生 Agent Loop | `plugins/dsh-ops-assistant/` |
| 持久化 | PostgreSQL 保存工单、队列、事件、证据快照与结论；Harness 卷保存模型会话 | `ops/schema.sql`、`compose.ops.yaml` |

### 执行流程

1. **先响应**：公共 API 在短事务内完成分级、初始分派，并登记通知与 AI 任务。P0 通知、升级使用独立进程；模型调用不持有派单事务或锁。
2. **再调查**：常驻 AI Worker 领取任务，Harness 按「组装上下文 → 模型推理 → 工具调用」逐步执行。路由和根因分析各自绑定独立任务与 Session。
3. **校验后提交**：工具经内部 Agent API 访问数据；后端校验引用、候选人和版本，再写入报告或路由建议。处理人审阅后形成正式结论。

### Harness、Skill 与工具

- **Skill 定义调查流程**：`skills/routing/SKILL.md` 规定如何核对归属、职责和值班；`skills/rca/SKILL.md` 规定如何追踪请求、读取错误前后文、引用证据与处理信息缺口。
- **工具提供数据与提交能力**：包括 `get_incident`、`get_trace`、`search_logs`、`read_log_context`、`search_incident_cases`、`submit_analysis_report` 等。后端限制租户、服务、环境、时间窗口与查询预算。
- **Harness 负责循环与会话**：插件不另写 ReAct 循环；前端展示调查摘要和工具记录，不把模型隐藏思维链作为产品字段。

### 恢复与去重

- `(租户, 工单, 任务类型, revision)` 唯一标识一次业务分析；页面刷新只读状态，不新增任务。
- Worker 通过数据库原子领取获得执行权；`owner + run_epoch` 校验阻止旧进程继续写入，同一 Session 另有进程锁防止并发执行。
- 失败或心跳超时后可显式恢复，复用原 Session、事件和剩余预算。发送结果不确定时先核对持久化历史，避免重复提交模型请求。
- 用户选择“重新分析”才创建下一 revision；通知、结果提交和人工操作通过幂等键与版本校验防止重复写入。

部署时公共 API 与内部 Agent API 分进程运行，分别限制连接与资源。PostgreSQL 同时保存业务数据和持久化任务队列；AI Worker 必须持续运行，单独打开前端不会执行排队分析。

## 3. 从空电脑启动到前端测试

以下步骤用于**本机体验**。命令适用于 macOS、Linux 或 Windows WSL 的 Bash / Zsh 终端；除了取得源码和填写个人 API Key，其余命令可按顺序复制执行。无需在宿主机安装 Python、Node、PostgreSQL 或 DeepSeek Harness，它们由 Docker 镜像安装。

### 3.1 准备 Docker 和源码

安装并启动 [Docker Desktop](https://docs.docker.com/compose/install/)，Windows 使用 Linux 容器并启用对应发行版的 [WSL 集成](https://docs.docker.com/desktop/features/wsl/)。Linux 也可安装 Docker Engine 与 Compose 插件。检查 Docker 服务和 Compose 可用：

```sh
docker version
docker compose version
```

将项目源码复制或解压到新电脑，在**项目根目录**打开终端。后续命令都在该目录执行；可先确认必要文件存在：

```sh
ls Dockerfile compose.ops.yaml config/ops.env.example
```

首次构建需要联网下载容器镜像、Python 和 npm 依赖；AI 分析需要访问 DeepSeek API。源码不包含模型密钥，也不需要复制旧电脑的 `.venv`、`node_modules` 或 `output`。

### 3.2 配置模型密钥

创建配置文件；已有 `.env.ops` 时保留原内容：

```sh
if [ ! -f .env.ops ]; then
  cp config/ops.env.example .env.ops
fi
chmod 600 .env.ops
```

按 [DeepSeek 官方说明](https://api-docs.deepseek.com/)申请可用的 API Key，用文本编辑器打开 `.env.ops`，将 `DEEPSEEK_API_KEY=` 补成自己的真实密钥。新电脑本机体验可保留其余模板配置：

| 配置 | 模板值 / 用途 |
|---|---|
| `OPS_AI_MODEL` | `deepseek-flash` |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com/anthropic` |
| `OPS_API_TOKENS` | 默认管理员令牌为 `ops-local-admin-token-change-me`，租户为 `demo` |
| `OPS_WEB_TOKEN` | 默认同上，由网关代工作台访问 API；必须对应 `OPS_API_TOKENS` 中的有效身份 |
| `OPS_HTTP_PORT` / `OPS_WEB_PORT` | 公共 API `8110`，前端 `8112` |
| `OPS_NOTIFICATION_URL` | 模板为 `http://host.docker.internal:9999/notify`，不是已提供的通知服务，首次体验暂不启用投递 |

**工作台访问令牌与 DeepSeek API Key 是两种凭据，均配置在服务端，页面无需输入。** 若使用旧版 `.env.ops`，需按模板补齐 `OPS_WEB_TOKEN`。固定令牌和密码仅用于本机演示，不用于公开部署。初始化示例和注入演练都会触发真实模型调用。

### 3.3 启动服务与常驻 AI Worker

先检查 Compose 配置，再启动前端、AI 和升级进程：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml --profile ai config --quiet
docker compose --env-file .env.ops -f compose.ops.yaml --profile ai \
  up --build -d ops-web ops-ai ops-escalate-p0 ops-escalate-standard
```

依赖服务会自动启动：PostgreSQL、建表程序、公共 API 和内部 Agent API。`ops-ai` 持续领取任务，关闭当前终端不会停止它。

此步骤不启动两个通知投递进程，页面中的通知会保持待发送；分派、升级计时、AI 分析和人工审阅仍可运行。接入真实通知见 3.7。

查看状态：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml --profile ai ps -a
```

`ops-migrate` 显示 `Exited (0)` 表示建表完成；其余已启动的服务应保持运行。继续执行下面的就绪检查，成功后再初始化数据：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml exec -T ops-api python - <<'PY'
import time
import httpx

for _ in range(20):
    try:
        response = httpx.get("http://127.0.0.1:8110/api/ops/health", timeout=2)
        response.raise_for_status()
        if response.json().get("ready"):
            print("工单 API 和数据库已就绪")
            break
    except (httpx.HTTPError, ValueError):
        pass
    time.sleep(1)
else:
    raise SystemExit("API 未就绪，请按 3.6 查看 ops-api 和 ops-postgres 日志")
PY
```

### 3.4 初始化团队、值班和示例工单

新数据库没有服务与人员配置，先在空演示租户中执行一次：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml exec -T \
  -e OPS_DEMO_TOKEN=ops-local-admin-token-change-me \
  ops-api python -m ops.demo --url http://127.0.0.1:8110
```

命令会创建支付团队、值班员、`pay-api` 服务、服务归属、兜底规则、示例日志和一张 P0 工单；输出包含 `incident_id`、`priority` 和 `operator`。AI Worker 自动领取这张工单的分析任务。

此命令**仅用于首次初始化**，检测到已有团队会拒绝覆盖。后续从前端注入新工单即可。如果修改过 `OPS_API_TOKENS`，将命令中的 `OPS_DEMO_TOKEN` 替换为工作台所用租户的管理员令牌，并同步核对 `OPS_WEB_TOKEN`。示例值班覆盖初始化后的 7 天，长期使用需通过配置 API 更新排班。

### 3.5 从前端验证完整流程

1. 打开 [工单工作台](http://127.0.0.1:8112/#/ops)，页面直接进入工单列表，无需输入令牌；默认顶部显示工作台身份 `admin / demo`。
2. 查看初始化生成的 P0 工单：应已有责任团队和处理人，可以立即确认接单，无需等待 AI。
3. 进入「工单注入」，选择 `pay-api`、`production`，点击一个 P0–P3 按钮。每次会创建独立演练，附带 13 条日志记录、3 个服务 span 和 1 条变更记录。
4. 打开新工单，在「AI 分析 → 调查过程」查看逐步产生的 Turn / Step。展开步骤，核对工具调用参数、返回结果和调查摘要。
5. 分析结束后查看根因假设，打开引用日志核对具体内容和前后文；证据不足时应显示信息缺口。
6. 点击「接纳分析」，确认正式结论生成；再创建另一张演练工单，测试「不接纳并改写」，填写人工根因、处理方式和原因，检查原报告与人工结论均被保留。

验收重点：**P0 先分派、AI 自动执行、步骤与证据可查、人工结论可追溯。** 刷新页面只查询进度，不应创建新任务；“重新分析”才会新增分析版本。

这里使用默认端口 `8112`。开发机曾使用的 `28120` 属于单独的隔离演示环境，不是新部署的默认地址。

### 3.6 查看日志与排查

AI 一直等待、失败或 worker 反复重启时，先查看执行进程日志：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml \
  logs --tail=100 -f ops-ai
```

按 `Ctrl+C` 只结束日志查看，不停止后台服务。接口或页面异常时查看：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml \
  logs --tail=100 ops-web ops-api ops-agent-api ops-postgres ops-migrate
```

| 现象 | 检查方式 |
|---|---|
| 页面无法连接 | 检查 Docker 是否运行、`ops-web` / `ops-api` 是否启动、访问端口是否为 `.env.ops` 中的 `OPS_WEB_PORT` |
| 工作台不可用或返回 401 | 检查网关的 `OPS_WEB_TOKEN` 是否对应 API 的 `OPS_API_TOKENS` 中的有效身份；修改后重新执行 3.3 更新容器配置 |
| 注入页面没有可选服务 | 检查 3.4 是否执行成功、工作台身份是否属于初始化的租户 |
| 分析始终等待、0 steps | 检查 `ops-ai` 是否持续运行，以及内部 Agent API 是否可用；无需反复点击重新分析 |
| 模型鉴权或调用失败 | 检查 API Key、账户可用额度、模型地址与容器网络 |
| 显示“证据不足” | 查看实际步骤和信息缺口；这是调查结果，不等于 Worker 未启动 |
| 通知保持待发送 | 首次体验尚未启动通知投递，按 3.7 接入后再测试 |

修改 `.env.ops` 中的模型配置后，重新创建 AI 容器，使新配置生效：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml --profile ai \
  up -d --force-recreate ops-ai
```

### 3.7 可选：接入真实通知

将 `.env.ops` 的 `OPS_NOTIFICATION_URL` 改为**通知容器可访问**的接收端地址，按需填写 `OPS_NOTIFICATION_TOKEN`。接收端负责短信、电话或企业消息投递，按 `Idempotency-Key` 去重，并返回包含 `receipt_id` 的 JSON；只有确实送达时才返回 `delivered: true`。接口协议见[后端说明](docs/ops-backend.md)。

配置完成后启动两个投递进程；已存在的待发送通知也会被处理：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml \
  up --build -d ops-notify-p0 ops-notify-standard
```

### 3.8 停止与再次启动

停止容器并保留数据库和 Harness 会话卷：

```sh
docker compose --env-file .env.ops -f compose.ops.yaml --profile ai stop
```

再次启动使用 3.3 的 `up` 命令，无需重复初始化数据；已启用通知时，再执行 3.7 的启动命令。持久化数据会保留；中断的 AI 任务需在前端按执行状态和剩余预算选择恢复，超出预算则显式重新分析。

## 4. 进一步阅读

| 文档 | 内容 |
|---|---|
| [工单设计](docs/ops-ticket-system-design.md) / [后端说明](docs/ops-backend.md) | 业务规则、部署、API、模型配置与恢复 |
| [工单前端](docs/ops-frontend.md) / [前端验收](docs/ops-frontend-acceptance.md) | 页面操作、权限、实时进度与浏览器验证 |
| [后端验收](docs/ops-backend-acceptance.md) / [真实模型验收](docs/ops-live-model-acceptance.md) / [演练注入验收](docs/ops-injection-acceptance.md) | 后端测试、实际模型执行与四级演练证据 |
| [独立部署清理验收](docs/ops-only-backend-acceptance.md) | 工单专用网关、依赖精简、接口移除与镜像验证 |
| [Harness 插件](plugins/dsh-ops-assistant/README.md) / [评测数据](data/ops-eval/README.md) | Skill、工具契约、运行限制与评测格式 |
