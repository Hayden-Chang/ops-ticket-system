# 运维工单后端验收

日期：2026-12-10，Asia/Shanghai。实现分支：`codex/ops-ticket-system-design`。

本文保留首次后端交付的 55 项确定性回归记录。随后接入官方真实模型的配置、实测报告及新增修复见[真实模型验收](ops-live-model-acceptance.md)。

本文中的旧业务兼容边界属于首次交付时的历史状态。当前网关、依赖和部署已收敛为独立工单系统，相关变更与定向验证见[工单独立部署清理验收](ops-only-backend-acceptance.md)。

## 验收范围与环境

- 新增完整工单域、公共 HTTP API、独立 Agent API、通知/升级/AI 进程、Harness 插件与两份 skill。
- 现有项目只改网关代理、依赖与镜像打包；原物流分派服务、Cadence 工作流及前端没有业务逻辑修改。
- 使用专门新建的 PostgreSQL 16 容器，测试类各自创建随机 schema，结束后删除。没有使用或修改已有规模实验数据库。
- 宿主 Python 3.12；FastAPI 0.165.1、Psycopg 3.3.9、httpx 0.29.0；真实 Harness SDK 与 runtime 固定 0.2.3a3。
- 模型服务是本机 Messages 协议测试桩。Harness、原生 Agent Loop、插件加载、工具、Session 持久化、HTTP API 和数据库实际运行；没有以模拟 Agent 代替 Harness。

## 用例与变更映射

| 测试文件 | 数量 | 对应变更与验证 |
|---|---:|---|
| `tests/test_ops_backend.py` | 31 | 分级、规则、兜底、并发告警去重、主备、接单交接、生命周期、日志快照/前后文/trace、证据校验、接纳改写、任务唯一键/epoch、通知重试和升级 |
| `tests/test_ops_edges.py` | 10 | 显式 P0、人员值班资格、跨任务证据、工具参数越界、并发日志重投、历史截止时间、租约重领、HTTP 人工审阅/SSE、进程路由隔离、演示初始化、升级接管 |
| `tests/test_ops_gateway.py` | 3 | Ops 未启用/不可达时的错误、认证与流式转发、原有物流读写路由行为 |
| `tests/test_ops_evaluation.py` | 4 | 输入与标签隔离、引用与因果区分、P0 误派、覆盖率分母、时间泄漏与跨分区故障组 |
| `tests/test_ops_harness.py` | 7 | 真实 6 步 RCA、5 步路由、同 Session 中断恢复、重复驱动拒绝、模型阻塞下 P0、工具 schema、隐藏推理不公开 |
| 合计 | **55** | 宿主全部通过，0 失败、0 跳过 |

选择依据：执行所有本次新增测试；网关既有路由用新增定向回归覆盖。原物流分派、归档、规则重算等代码未变化，未把其全量历史测试作为无关的追加运行。

最终命令：

```sh
OPS_TEST_DATABASE_URL='postgresql://USER:PASSWORD@127.0.0.1:PORT/isolated_test_db' \
OPS_TEST_HARNESS=1 .venv/bin/python -m unittest discover -s tests -p 'test_ops_*.py' -v
```

本次完整运行：55 tests，48.834 秒，OK。随后对插件增加原生 `concludeTurn()` 约束，重新执行全部 7 项 Harness 测试，保证结构化提交后不额外调用模型。其余生产代码及对应测试未改变，复用前次 48 项证据。

随后用实际 Linux ARM64 `ops-ai` 镜像再次运行同一组 55 项测试：24.764 秒，全部通过、0 跳过。镜像内 FastAPI 0.166.0、Psycopg 3.3.10、Pydantic 2.14.4 与匹配的 Linux Harness runtime 均经过该轮验证。该重跑针对部署平台及依赖版本变化，不是无理由重复测试。

## P0 故障注入

运行真实 Harness，故意阻塞模型 HTTP 请求。在阻塞期间通过公共 HTTP API 连续提交 5 条 P0，分别检查确定性负责人，再通过真实 HTTP 通知接收端取得回执，推进可控时钟至响应截止时间并执行升级。

完整验收运行中的接入耗时：37.43、35.63、33.29、33.91、30.08 毫秒；5 条全部分派，取得 6 个通知回执，5 条全部产生升级。原模型任务可取消，状态正确落为 cancelled。该用例的失败阈值是单条接入 2 秒；数值仅代表本机小样本故障测试，不是生产 SLO 或规模压测结论。

另外验证普通通知处理阻塞不占用 P0 通知执行通道，模型未配置时工单仍可创建、分派与升级，升级接收者可以实际接管未确认工单。

## 修复并保留回归的问题

- 任务状态写入与人工关单锁顺序相反：统一先锁工单再锁任务，增加锁顺序回归。
- 已完成任务无法查询提交状态：允许经过 owner/epoch 校验后读取终态，避免恢复时误认为未提交。
- 来源明确为 P0 被默认 severity 映射降成 P2：显式级别增加不可自动降低的下限。
- AI 候选仅校验人员有效性，没有校验当前值班：提交时再次检查主备排班。
- 同一 run 重复启动会把原任务错误标为 failed：重复驱动直接返回 ALREADY_RUNNING；新恢复者遇到旧驱动仍在执行则明确 SESSION_OWNED。
- 日志重复采集采用按不可变源身份排序的短事务去重；通知重领采用 attempt 与 owner 防旧回执写入。

前五项已有失败复现后再修复的测试记录；其余通过并发与边界测试覆盖。测试夹具中时间类型、报告响应形状等预期错误已按实际接口修正，没有放宽业务断言。

## 构建与资料

- Python 编译检查、Node 插件语法检查、`git diff --check` 通过。
- 原 Compose 与独立 Ops Compose 均通过 `config --quiet`。
- 后端与 ops-ai Docker target 均成功构建，AI 镜像短 ID 为 `ed797db5bff4`。默认索引在本机虚拟机内下载缓慢，验证时通过 `PIP_INDEX_URL` 构建参数使用本机已配置的包镜像；代码默认仍为 PyPI。
- 本地原始结果位于 `output/ops-backend/all-tests.log`、`harness-final.log`、`linux-tests.log`、`p0-fault-evidence.json` 与 `source-manifest.json`，该目录按项目规范不进入 Git。
- 标注示例与离线评测器能运行；四条合成记录的质量门禁为 false，未将示例预测当作真实模型质量评测结果。

SDK 0.2.3a3 关闭过程中会输出未显式关闭 pipe 的 ResourceWarning，Starlette 测试客户端提示 httpx 兼容层弃用；没有隐藏这些依赖告警，相关测试仍通过，运行进程在有界 shutdown 后退出。首次验收使用模型测试桩；后续已补做[真实付费模型测试](ops-live-model-acceptance.md)。真实短信/电话送达、生产日志采集、SSO 和生产容量不在这两次本地验收的范围内。
