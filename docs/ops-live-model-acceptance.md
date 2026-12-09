# 官方真实模型配置与验收

日期：2026-12-10，Asia/Shanghai。分支：`codex/ops-ticket-system-design`。本记录补充[首次后端验收](ops-backend-acceptance.md)。

## 实际配置

- Provider：`deepseek-official`；模型：`deepseek-flash`；端点：`https://api.deepseek.com/anthropic`。
- 使用已有的有效 DeepSeek 凭据，保存到本机 `.env.ops`，权限 `0600`，Git 与 Docker 构建上下文均排除该文件。公开模板为 `config/ops.env.example`。
- 官方模型列表请求成功，包含 `deepseek-flash`；实际 Messages 生成请求成功，回复 `READY`，usage 为输入 10、输出 2 token。该检查会真正调用付费模型，不只是检查环境变量存在。
- DeepSeek Harness Python SDK 与官方 runtime 为 `0.2.3a3`，通过项目插件加载 skills、执行工具、保存 Session 和恢复。未复制或重写 Harness 的 Agent Loop。
- AI worker 启动时验证模型配置；缺失 key 或不合法端点会在领取任务之前失败。公共 API、确定性派单和 P0 升级不调用这个模型探活。

这次配置的是生产服务提供的真实模型。本次验收在本机隔离环境运行，并不代表已部署到远端生产环境。

## 输入、执行与观察边界

工单、团队、值班、历史案例、trace 与日志是合成数据。模型回复、工具选择、工具参数和最终分析均来自官方真实生成；不使用 `ModelFixture`，不向模型提供标准答案，不在测试脚本中指定工具调用顺序。测试脚本在运行后断言真实结果。

公共/内部 HTTP API、PostgreSQL、插件、原生 Agent Loop 和持久化 Session 都实际运行。使用专门创建的 PostgreSQL 16 容器，各类测试使用随机 schema；未连接已有生产规模实验数据库。测试任务及数据库清理后，脱敏事件、报告和受限会话文件仍保留在本机 `output/ops-live-model/`。

## 五个真实模型场景

| 场景 | 实际结果 | steps / 数据查询 | 累计 token | 单次耗时 |
|---|---|---:|---:|---:|
| 跨服务 trace 与 error 前后日志 | 读取 gateway → pay-api → database；引用本任务日志行，生成有证据的假设；处理人通过 HTTP 拒绝并改写根因和处理方式 | 7 / 11 | 35256 | 17.356 秒 |
| 服务没有登记归属 | 结合职责、已确认历史案例与当前值班，推荐 payment / alice；隔离测试开启门禁后成功应用 | 5 / 5 | 14595 | 7.816 秒 |
| 没有日志或 trace 数据 | 返回 `insufficient_evidence`，假设列表为空，说明缺失信息和后续调查建议 | 5 / 10 | 20750 | 12.318 秒 |
| 模型运行期间接入另一个 P0 | 等到真实模型已产生回复且任务仍在运行，再提交 P0；约 **40.80 毫秒**完成确定性派单；原 P0 的模型建议不能改动兜底负责人 | 4 / 5 | 13096 | 7.646 秒 |
| 主进程中断后恢复 | 在真实工具返回日志后注入中断；原任务、原 Session 恢复，run_epoch 从 1 变 2，只有一份报告；处理人通过 HTTP 接纳 | 9 / 9 | 39286 | 20.369 秒 |

耗时包含本机测试准备、运行与取证，恢复场景包含两次 runtime 启停；不是纯模型推理时延。token 是各轮输入与输出累计，不是独立上下文长度，也不是最终生成字数。P0 数值来自单次小样本并发验证，不是生产容量或 SLO 结论。

接纳和拒绝改写均断言：正式结论生成正确版本，原 AI 报告正文保留，工单仍只有原分析任务，没有因审阅重新调用模型。

## 实测暴露的问题与修复

1. **模型可见参数契约与后端不一致。** 原 schema 允许 `read_evidence_snapshot(line=0)`，后端却要求从 1 开始，真实模型因此多绕一轮。检查同时发现 limit、offset、上下文数量的边界缺失。新增测试用相同边界值对照 schema 和真实工具端点，在修复前的隔离副本中得到 7 个预期失败子项；修复 schema 并重新生成工具契约后通过。
2. **多轮累计预算不足。** 首次真实 RCA 在 9 steps、38576 token 时触发 `BUDGET_EXHAUSTED`，未产出报告。原 32768 默认值忽略多轮重复上下文成本；默认提高到 131072，保留 180 秒、16 steps、30 次查询和每次 4096 输出 token 的限制。既有任务预算快照不会被重置。新增测试验证用量事件去重、恢复不清零及用尽后禁止工具执行。
3. **有引用不等于所有因果表述都成立。** 第一次可完成的报告把运行时活跃连接数推断成连接池配置上限。修订 RCA skill，明确区分观测状态、配置、故障机制和更深层原因；summary 与 hypotheses 采用同一证据要求，完整快照不重复查询。重测报告明确保留配置、连接持有者、泄漏/流量等信息缺口，且使用工单语言。

最后一项是对本次输出的人工式内容核查和提示约束改进，并不是已建立自动因果真值判定。报告仍可能使用“池占满”等比观测更强的措辞；测试证明引用真实且流程可执行，不证明每个自然语言结论都正确。最终结论仍需处理人接纳或改写；本轮小样本不作为开启生产自动路由的质量评测集，默认门禁保持关闭。

## 自动化检查与证据

真实模型测试文件为 `tests/test_ops_live_model.py`，需显式 `OPS_TEST_REAL_MODEL=1` 才能调用付费模型。默认测试发现不会静默消耗真实模型额度。

```sh
# 使用本机已经配置的 .env.ops；报告不输出 key。
.venv/bin/python -m ops.model_check --env-file .env.ops

# DSN 必须指向专用测试数据库；测试会创建和清理随机 schema。
PYTHONPATH=tests \
OPS_TEST_DATABASE_URL='postgresql://USER:PASSWORD@127.0.0.1:PORT/isolated_test_db' \
OPS_TEST_REAL_MODEL=1 \
.venv/bin/python -m unittest test_ops_live_model -v

# 不调用付费模型的确定性回归；仍使用真实 Harness runtime。
PYTHONPATH=tests \
OPS_TEST_DATABASE_URL='postgresql://USER:PASSWORD@127.0.0.1:PORT/isolated_test_db' \
OPS_TEST_HARNESS=1 \
.venv/bin/python -m unittest test_ops_backend test_ops_edges test_ops_harness test_ops_model_config -v
```

测试选择依据：默认预算影响工单/任务初始化，工具契约影响日志与路由调用，插件 skill 读取影响 Harness，worker 配置影响任务领取。因此运行对应后端、边界、Harness 与模型配置测试；未追加与此次变更无关的物流 UI、网关或离线评分器测试。

最终确定性回归为 **55 tests，47.283 秒，0 失败、0 跳过**：后端 33 项、边界 10 项、Harness 7 项、模型配置 5 项。Python 编译、Node 插件语法、工具 schema 同步、Compose AI profile 配置及 `git diff --check` 均通过。

真实模型最终证据由 `live-final.log` 的 4 项通过和 `live-remaining.log` 的路由通过组成。路由测试通过后只修改 RCA skill、其他用例的审阅/P0 断言及独立配置单测；路由生产代码、skill、输入、模型与测试方法均未改变，因此复用其真实结果。

本机证据目录：

- `output/ops-live-model/model-check.json`：官方端点与真实短回复。
- `output/ops-live-model/test_*/result.json`：任务状态、usage、工具调用、事件、真实报告或路由建议，以及接纳/改写结果。
- `output/ops-live-model/test_root_cause_with_cross_service_trace_and_error_context/baseline-budget-failure.json`：第一次真实预算失败。
- `output/ops-live-model/test_*/before-semantic-review.json`：skill 收紧前的实际输出，保留问题证据。
- `output/ops-live-model/prefix-tool-contract.log`、`contract-config-tests.log`：契约修复前失败与修复后通过。
- `output/ops-live-model/regression-final.log`、`verification.json`、`source-manifest.json`：最终回归结果与源码对应关系。

原始 Harness Session 保存在各测试目录的 `sessions-*` 中，访问范围受目录权限限制。公开进度只记录调查摘要、实际工具与证据，不公开隐藏推理或认证头。

SDK 退出时仍会报告已知 pipe ResourceWarning；Starlette 会提示 httpx 测试兼容层弃用。告警保留在日志中，实际 runtime 已退出，没有因此把失败或跳过算作通过。
