# 四级工单与日志注入验收

日期：2026-12-10（Asia/Shanghai）。分支 `codex/ops-ticket-system-design`，基于 `aaafae3` 工单前端继续开发。本次增加工单注入页面和真实后端接口，点击按钮即写入源数据、派单并登记分析任务。

## 交付行为

- `/#/ops/inject` 提供 P0 / P1 / P2 / P3 四个按钮，分别注入数据库连接耗尽、缓存认证失败、上游 503、备份目录权限异常。可选择现有服务和环境。
- 每次写入 13 条日志记录（含多行错误堆栈、错误前后文、不同请求和无 trace 的背景日志）、三个跨服务 span、一个相关变更。三个 span 共用同一个 trace ID。
- 源数据、工单、初始分派、通知任务和 AI 任务在同一短事务提交。失败全部回滚；API 不调用或等待模型。
- 继续使用现有服务归属、值班和兜底规则。规则可提升请求级别，页面显示实际级别。配置完整时直接派到值班人；缺少归属时先兜底，同时登记独立路由任务。
- 管理员或调度员可注入；接口校验权限、租户和有效服务。成功后再次点击是新的演练；提交中阻止重复点击；不确定的提交重试沿用幂等键。
- 最近 20 次注入每三秒更新。可查看源日志、进入现有工单详情，观察 AI 阶段与步骤、查看证据、接纳或改写结果。读取和刷新均不创建新任务。
- 对合成注入任务，后端将日志和变更检索额外限制在本次注入身份内，保留同次注入的完整上下文。真实业务任务的原检索范围不变。

## 验收环境

使用已隔离的 `ops_ui` 数据库、`ops_ui_acceptance` schema、`ui-demo` 租户。Docker context 为 `colima-assignment-dev`，容器 `assignment-ops-ui-01a25a60`，PostgreSQL 16 / 55440；未切换全局 context，未修改原物流规模实验库。

API 在 `127.0.0.1:28110`，现有网关与生产静态构建在 `127.0.0.1:28120`。浏览器入口为 <http://127.0.0.1:28120/#/ops/inject>；本机演示管理员令牌为 `ops-ui-admin-demo-token`。

模型来自私有 `.env.ops` 的 `deepseek-flash`，由真实 DeepSeek Harness 执行。合成告警和日志是输入，分析报告是实际模型生成结果。常驻执行入口为 `scripts/ops_ui_lab.py worker`，不使用预制报告。外部通知 worker 未启动，没有向外部人员发送消息。交付源码与静态包共 145 个文件通过私有凭据内容扫描，`.env.ops` 权限为 `0600`。

## 测试与边界

| 检查 | 结果及覆盖 |
|---|---|
| `test_ops_priority` | 3 项通过；显式四级保留、规则可提升、原告警别名默认值 |
| `test_ops_injections` | 8 项通过；完整场景、提交原子性、四级分派、并发幂等、回滚、兜底、租户权限、跨次演练隔离 |
| 现有后端定向回归 | 17 项通过；派单、告警去重、日志上下文、跨服务 trace、脱敏快照、AI 不可用时的 P0 通知升级、API 权限及读取边界 |
| 隔离修复后的重验 | 上述 8 项注入测试和 3 项日志/trace/快照回归全部通过，不重复计入独立测试数量 |
| `npm run test:ops` | 15 项通过；现有请求、幂等、权限与进度处理 |
| `npm run build` | TypeScript 检查与 Vite 生产构建通过 |
| `py_compile` / `git diff --check` | 通过 |

本次共覆盖 28 项不同后端检查，未扩展为整个物流或工单后端全量回归。相关原有 17 项的精确测试名保存在 `output/ops-injection/backend-regression-tests.log`。新增检查可用以下命令复现（测试使用临时 schema）：

```sh
PYTHONPATH=tests OPS_TEST_DATABASE_URL=postgresql://ops_ui:ops_ui_local_only@127.0.0.1:55440/ops_ui \
  .venv/bin/python -m unittest test_ops_priority test_ops_injections -v
```

## 实际浏览器与模型

`scripts/acceptance_ops_injection.js` 分两阶段运行。注入阶段在模型 worker 停止时操作真实页面和网关，验证：四按钮、P0 先分派、双击只提交一次、服务端已提交而客户端丢失响应后的幂等重试、每次完整源数据、日志弹窗、刷新历史、375px 布局、无可用服务的禁用态、处理人权限限制。只有无服务空态使用 GET 响应替换，其余业务写入全部走真实 API。

修复后的注入阶段，P0 从点击到观察到负责人和排队任务为 263 ms（包括浏览器往返和断言）。这是单次本机观察，不能作为生产 P0 容量或延迟承诺。P0 此时已分派给值班人 `alice`，RCA 为 `queued`；模型恢复后继续同一个任务。

第二阶段的四份真实报告、所有证据均来自对应注入、详情页审阅入口和刷新不重触发检查全部通过。四个真实模型任务均已完成；全部引用通过本次注入身份核对。

| 级别 | 任务 ID | 状态 | steps | 累计 token | 引用日志行 |
|---|---|---|---:|---:|---:|
| P0 | `d07b9cef-918d-4f4a-a803-96d3914e2c65` | succeeded | 7 | 48,885 | 16 |
| P1 | `4295a564-95b9-4645-8ed0-a3cdfc12b45c` | succeeded | 8 | 57,629 | 11 |
| P2 | `76ce987f-29a6-4906-b036-0c2f967e59de` | succeeded | 7 | 47,295 | 12 |
| P3 | `9026b962-2c3d-43f8-b166-616a65ed9bb2` | succeeded | 6 | 40,509 | 11 |

上表 token 为后端累计计数，不是计费账单。证据是快照中的日志行，多行堆栈或不同快照引用可能使其数量多于 13 条源记录。该验收证明任务、检索、证据与审阅页面贯通；报告仍是待处理人确认的根因假设，不把模型文字视为确定事实。接纳、改写的写入行为沿用已有[前端验收](ops-frontend-acceptance.md)，本次在新报告上核对入口与显示。

## 发现与修复

1. 旧分级逻辑把没有别名映射的显式 P3 先默认成 P2，再取两者较高等级，导致 P3 意外变 P2。新回归在隔离旧源码副本中准确复现 `P2 != P3`，修复后显式级别正确保留，现有规则仍可提升。
2. 第一轮真实模型测试发现，同一服务连续注入时，模型不传 trace 过滤的时间窗检索会混入邻近演练日志。四个任务虽完成，P0/P1/P3 的报告引用了其他注入的数据，因此该轮不计为最终验收。新增回归在隔离未修复副本复现，再按注入身份限制日志和变更检索。旧报告和失败证据保留，重新点击四个按钮产生新的任务重新验收，没有覆盖报告或重置历史。
3. 测试准备曾使用不存在的观测时间列、相同固定时间下假设任务领取顺序，已改为跨连接检查提交可见性、在创建第二任务前领取第一任务。一次旧源码回归调用解析后的 Python 路径绕过虚拟环境，改用虚拟环境的绝对路径。均属于测试环境或测试准备错误，原失败日志保留；业务断言没有删除。

## 证据文件

- `output/ops-injection/browser-injection.log`：最终四次实际按钮操作、注入/工单/任务 ID。
- `output/ops-injection/browser-results.log`：最终四份报告、对应证据、审阅入口与只读刷新断言。
- `output/ops-injection/real-model-results.json`：实际任务计数、完整报告和本次注入证据核对。
- `output/ops-injection/real-model-worker.log`、`output/ops-ui/harness/`：真实工具调用和模型 session。
- `output/ops-injection/{backend-injection-tests,backend-regression-tests,scope-regression-tests}.log`。
- `output/ops-injection/{priority-before-fix,scope-before-fix}.log`：两个缺陷的修复前回归失败。
- `output/ops-injection/*before-scope*`：第一轮模型/浏览器记录，保留用于对照。
- `output/ops-injection/verification.json`：源码和最终静态包哈希、交付 commit 及安全检查摘要。
- `output/playwright/ops-injection/`：四按钮、原始日志、手机布局和真实报告截图。

源数据与模型产物在忽略的 `output/` 中保存，模型密钥不进入前端。页面及 API 仅在本机监听。本次未将服务部署到外部生产环境。
