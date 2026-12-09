# 工单前端验收记录

日期：2026-12-10（Asia/Shanghai）。分支 `codex/ops-ticket-system-design`，实现基于 `2e76fea` 后端及真实模型配置。前端接现有公共 API 和实际项目网关，不使用静态报告替代联调。

## 环境与隔离

- Node v25.9.0；Python 3.12；React 19.1、TypeScript 5.8、Vite 6.3.5；Chromium / Playwright CLI。
- Docker context 显式指定 `colima-assignment-dev`；独立容器 `assignment-ops-ui-01a25a60`，PostgreSQL 16，端口 55440，数据库 `ops_ui`，schema `ops_ui_acceptance`。
- 真实 API 在 28110；同源网关与 `web/dist` 在 28120；预览 `http://127.0.0.1:28120/#/ops`。
- 25 个合成工单，覆盖 P0、正常报告、证据不足、归属缺失和分页。没有访问或修改原物流规模实验数据库。
- AI 使用私有 `.env.ops` 已配置的官方 `deepseek-flash`，通过 DeepSeek Harness 0.2.3a3 实际生成。告警和日志是合成验收输入，模型报告来自真实调用。
- 生产密钥未写入仓库或前端构建；扫描 138 个交付文件通过，私有环境文件权限为 `0600`。演示令牌只属于此隔离 lab。

## 测试选择与结果

| 修改边界 | 验证 | 结果 |
|---|---|---|
| 认证请求、网络失败、幂等键、权限、进度去重、证据上下文、恢复入口 | `npm run test:ops`，两个新单元测试文件 | 15 项通过 |
| 新 `/me`、公共工单 API 权限、接单与读取不触发模型 | `test_ops_backend.OpsApiTests` | 3 项通过 |
| 审阅版本与进程边界 | `test_ops_edges.OpsBoundaryTests.test_http_review_rewrite_sse_cursor_and_process_isolation` | 1 项通过 |
| 工单网关转发与原物流路由边界 | `test_ops_gateway` | 3 项通过 |
| TypeScript 与生产静态包 | `npm run build` | 通过 |
| 新 ops-web 服务与模型 profile | `docker-compose --env-file .env.ops -f compose.ops.yaml --profile ai config --quiet` | 通过 |

API 测试精确命令：

```sh
PYTHONPATH=tests OPS_TEST_DATABASE_URL=postgresql://ops_ui:ops_ui_local_only@127.0.0.1:55440/ops_ui \
  .venv/bin/python -m unittest test_ops_backend.OpsApiTests \
  test_ops_edges.OpsBoundaryTests.test_http_review_rewrite_sse_cursor_and_process_isolation \
  test_ops_gateway -v
```

仅运行此次修改相关的测试，没有重跑全部物流功能或全部后端测试。生产路径通过实际 Python 网关读取构建后文件验收；未声称重新部署了完整生产 Compose 集群。

## 浏览器自动验收

`scripts/acceptance_ops_frontend.js` 包含 6 个明确场景，均已执行并通过：

| 场景参数 | 实际断言 |
|---|---|
| `queue` | 无效令牌拒绝；真实身份；20/5 游标分页；P0 筛选重置页码；AI 未运行时可接单；刷新和重载不增加任务；暂停/恢复观察 |
| `review` | 真实生成报告可读；引用日志及 INFO/WARN 前后文；其他请求的 trace 标识；日志 HTML 不执行；步骤展开；拒绝并改写；原 AI 内容不变；接纳响应丢失后同幂等键重试只写一个结论 |
| `boundaries` | 并发版本冲突保留草稿；明确载入新版本后提交；证据不足无虚构假设；路由建议未覆盖兜底负责人；503 保留原数据并恢复；375×812 与 812×375 无页面横向溢出；非负责人和 viewer 权限 |
| `resume` | 真实工具调用后注入的任务失败可见；显式恢复同任务同 session；页面重载不重复创建任务 |
| `recovered` | 真实模型继续原 session；epoch 增加、累计步骤保留；显式创建下一 revision；取消排队任务；原报告仍可查看 |
| `checks` | 最终构建空筛选结果；响应丢失后的接纳重试；证据不足被接纳后仍是“根因未确定”；刷新不触发新调查 |

额外在真实模型运行过程中捕获“分析中 / 1 steps / 已用时 3 秒”，同时工单已处于“处理中”。这是前端不等待 AI 的实际观察，不作为 P0 整体服务容量或延迟基准。

本次 5 个任务产生有效终态：两份带具体日志引用的根因报告、一份查询服务证据不足报告、一份路由建议、一份退款服务恢复后证据不足报告。模型产生的具体文字不是固定测试答案。

| 任务 | 最终状态 | 累计 steps | 累计 token |
|---|---|---:|---:|
| P0 支付故障、人工改写 | succeeded | 8 | 42,805 |
| 支付回调、人工接纳 | succeeded | 9 | 53,334 |
| 查询服务无日志 | insufficient_evidence | 6 | 24,015 |
| 退款服务路由建议 | succeeded | 6 | 19,926 |
| 退款 RCA 第 2 次、原会话恢复 | insufficient_evidence | 11 | 45,210 |

恢复任务 `3b95ee97-fd7e-425d-b356-ba8f757d5021` 在真实日志检索后中断，保存了 3 steps / 7,976 tokens；恢复后继续同 session，累计至上表值，未重置预算。上表 token 是后端累计计数，不是计费账单。

## 发现与修复

1. 浏览器原生 `fetch` 不能绑定到客户端类实例。新增回归测试在隔离副本确认旧实现因 receiver 错误失败，修正为普通函数调用后通过；真实浏览器登录与查询也通过。
2. 已完成操作的幂等键不能用于之后再次恢复同一任务。新增回归测试在隔离副本证明旧实现复用已成功请求的键，改为成功后结束该操作；不确定失败继续保留原键。单元测试与最终浏览器的响应丢失重试均通过。
3. 报告区域改用有语义的 section，浏览器可以按具名 region 访问。其余验收中的文本框标签、区域精确匹配和旧文档缓存问题属于选择器/加载修正，保留原失败记录；未删除业务断言。
4. 首次恢复场景等待超过原任务 180 秒时间预算，服务端正确拒绝，并在弹窗显示预算耗尽。未修改该任务预算或历史。通过界面显式创建下一次 RCA 后，重新注入故障并在原预算内恢复成功。原超时任务仍保留。

## 证据与有效范围

- `output/ops-ui/frontend-unit-tests.log`、`frontend-build.log`、`backend-api-tests.log`。
- `output/ops-ui/browser-{queue,review,boundaries,resume,recovered,final-checks}.log`；最终构建运行时检查在 `browser-final-build.log`。
- `output/ops-ui/real-model-*.log`、`backend-evidence.json`、`verification.json` 和实际 Harness session 文件。
- 两个隔离副本的回归失败：`fetch-prefix.log`、`resume-prefix.log`。
- `output/playwright/ops-ui/` 下列表、P0 等待/运行、证据弹窗、人工改写、路由、移动端和恢复截图。

前端请求修复后的最终构建再次验证了实际接纳重试和恢复流程；早期正常列表、证据与改写结果按未变的页面/接口边界复用，最终检查补齐受请求生命周期修改影响的路径。新增心跳超时入口由明确的边界单元测试覆盖，恢复执行权仍以服务端为准。此次没有更改原网关业务转发代码或其他物流页面。

此环境未连接正式业务日志采集、企业 SSO 或外部通知渠道，通知保持实际的“待发送”状态；没有向外部人员发送消息。预览服务仅监听本机。可关闭本次 28110 / 28120 进程并停用指定容器回收资源，勿使用全局 Docker/浏览器清理命令。
