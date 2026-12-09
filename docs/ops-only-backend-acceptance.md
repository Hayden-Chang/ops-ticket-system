# 工单独立部署清理验收

日期：2026-12-10，Asia/Shanghai。分支：`codex/ops-ticket-system-design`。

本次移除物流业务代码和部署依赖，项目只保留运维工单系统。工单分派、AI 调查、日志证据、人工审阅和工作台身份代理继续使用现有实现。

## 清理范围

删除 50 个物流专用文件：

- `services/assignment.py`、`services/workflow.py`，以及只服务于物流的 `common/`、`proto/`、`cadence/`。
- 原 `compose.yaml`；工单部署入口为 `compose.ops.yaml`。
- 物流验收、压测、SQL 数据生成脚本及其单元测试。
- 物流设计、架构、验收和规模实验文档。

`services/gateway.py` 现在只提供静态页面与 `/api/ops/*` 转发；删除物流 RPC 路由和旧健康、指标接口。健康检查使用 `/api/ops/health`，未知 API 不再回落为前端页面。`requirements.txt` 移除 `boto3`、`grpcio`、`protobuf`、`redis`，Dockerfile 不再复制 `common/`。

工单前端已经独立，本次没有改动页面代码。前端测试中用于证明旧入口不可访问的反向断言继续保留。历史工单验收文档保留原结果，并注明旧兼容边界已失效。

## 验证结果

| 验证 | 结果 | 覆盖内容 |
|---|---|---|
| Linux 网关镜像内 16 项测试 | 通过，0.640 秒 | 物流接口移除、静态资源和页面路径、SSE/认证转发、工作台身份边界、模型配置检查 |
| PostgreSQL 定向回归 5 项 | 通过，3.303 秒 | 演练注入与日志、租户权限、首次初始化、人工改写与 SSE、无模型时的 P0 分派 |
| Linux AI 镜像内 2 项 Harness 集成 | 通过，7.545 秒 | 原生 Harness 六步日志调查、模型阻塞期间 P0 分派/通知/升级 |
| `gateway` 与 `ops-ai` 镜像构建 | 通过 | Python 依赖安装、SDK/runtime 安装、TypeScript 检查与 Vite 生产构建 |
| 镜像文件与依赖检查 | 通过 | 两个镜像均无物流模块及 `boto3`、`botocore`、`grpcio`、`protobuf`、`redis` |
| 工单 Compose 配置 | 通过 | 使用 `config/ops.env.example` 校验 AI profile，不启动部署 |

上述 23 项是针对清理影响范围选择的测试，不是全量历史测试重跑。数据库用例在随机 `test_ops_*` schema 中运行，结束后删除；没有修改已有工单数据。

网关移除断言先在旧源码快照中执行并失败，修改后通过。宿主机静态资源测试曾因 macOS 临时目录的符号链接解析失败，已修正测试夹具的路径解析并单独重验；生产网关原本已使用解析后的绝对路径。随后在 Linux 镜像内运行对应完整测试组。

### AI 与 P0 边界

Harness SDK/runtime 固定为 `0.2.3a3`，实际运行插件、工具、Session 和调查流程。模型与通知接收端使用本地协议测试桩，本次没有调用付费模型或外部通知渠道。

故意阻塞模型请求时，5 张 P0 均完成初始分派，接入耗时分别为 15.35、59.04、51.72、55.43、53.31 毫秒；取得 6 个通知回执，5 张工单均完成到期升级。该结果只说明本机故障注入用例通过，不代表生产容量或延迟承诺。

依赖仍输出 Starlette TestClient 弃用提示、FastAPI 多方法代理路由的重复 Operation ID 提示，以及 Harness SDK 关闭 pipe 的 ResourceWarning；本次没有隐藏告警或扩大范围修改这些行为。

## 复现测试

在已安装工单依赖的项目根目录运行无数据库测试：

```sh
PYTHONPATH=tests .venv/bin/python -m unittest \
  test_ops_gateway \
  test_ops_workspace_access.WorkspaceProxyTests \
  test_ops_model_config -v
```

下面的命令需要事先将 `OPS_TEST_DATABASE_URL` 指向可创建测试 schema 的 PostgreSQL。不要省略该配置而误连默认数据库。

```sh
: "${OPS_TEST_DATABASE_URL:?请先设置独立测试数据库连接}"
PYTHONPATH=tests .venv/bin/python -m unittest \
  test_ops_workspace_access.WorkspaceApiTests \
  test_ops_edges.OpsBoundaryTests.test_demo_bootstrap_uses_public_api_and_refuses_existing_organization \
  test_ops_edges.OpsBoundaryTests.test_http_review_rewrite_sse_cursor_and_process_isolation \
  test_ops_backend.OpsIncidentTests.test_priority_assignment_and_no_model_dependency -v

OPS_TEST_HARNESS=1 PYTHONPATH=tests .venv/bin/python -m unittest \
  test_ops_harness.OpsHarnessTests.test_actual_harness_multistep_log_analysis \
  test_ops_harness.OpsHarnessTests.test_p0_http_assignment_notification_and_escalation_while_model_is_blocked -v
```

Harness 用例需要安装 `requirements-ai.txt`。本次两组 Linux 测试分别在新构建的网关和 AI 镜像内运行，不依赖宿主机遗留包。

## 证据与保留边界

原始日志和清单位于忽略目录 `output/ops-only-backend/`：

- `deleted-files.json`、`candidate-manifest.json`：删除清单与构建源码 SHA-256。
- `before-removal-test.log`、`gateway-static-recheck.log`：修改前反例和宿主夹具修正结果。
- `linux-gateway-tests.log`、`database-regression.log`、`linux-harness-tests.log`、`p0-fault-evidence.json`：测试与 P0 故障注入证据。
- `gateway-image-build-attempt2.log`、`ai-image-build.log`、`deployment-check.json`、`compose-config-recheck.json`：构建、依赖检查和配置校验。

本机 Docker CLI 没有加载 Compose/buildx 插件；构建使用传统 `docker build`，配置校验改用已安装的 `docker-compose`，未修改 Docker 全局配置。构建镜像分别为 `assignment-ops-gateway:ops-only-o70h5eww`（`275ea653afef`）与 `assignment-ops-ai:ops-only-o70h5eww`（`0e2edf43224c`）。验证容器已删除。

删除前的源码和未提交改动保存在项目外的 `/private/tmp/assignment-ops-only-o70h5eww/baseline/`，并保存了原始 diff 与文件哈希。已有数据库、数据卷、历史验收产物和本机虚拟环境均保留；删除的 Python 模块对应缓存已移出项目。

本次没有提交 Git，也没有重启现有预览服务或 AI Worker。已有 Python 进程需要在后续正常重启时加载本次网关修改。
