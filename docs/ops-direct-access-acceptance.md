# 免令牌工作台验收

日期：2026-12-10（Asia/Shanghai）。基于 `b66246a`，分支 `codex/ops-ticket-system-design`。用户要求工单列表和工单注入不再需要输入令牌。

## 已实现行为

- 删除前端令牌输入、登录提交、记住连接和退出连接。打开列表、注入或详情地址即加载工作台。
- 浏览器不发送 Authorization，不存储凭据；旧版本的 sessionStorage 令牌在进入时清除。无法读取工作台时展示错误和重新加载入口，不退回登录表单。
- 网关使用服务端 `OPS_WEB_TOKEN` 选择固定租户和工作台身份。工单分派仍按业务规则产生主责，注入和人工审阅的审计作者为工作台身份。
- 只有页面实际需要的列表、目录、注入、详情、调查、证据、审阅和任务控制路径获得服务端身份。其他配置、采集和内部 worker 接口继续使用原鉴权，显式提供的 Authorization 不会被替换。
- 配置接入 Compose 和私有 `.env.ops`，前端构建无凭据。Vite 通过工作台网关转发，并保留浏览器原始 Host，开发模式的同源写请求正常。

本机工作台仍为 <http://127.0.0.1:28120/>。当前网关、API 和真实模型 worker 已联通，浏览器不需要任何演示令牌。

## 增量检查

| 边界 | 选择及结果 |
|---|---|
| 新网关身份、允许的页面路径、拒绝跨站请求、显式身份保留、缺少配置 | `test_ops_workspace_access.WorkspaceProxyTests`：5 项通过 |
| 无令牌 HTTP → 网关 → 实际 Ops API → 数据库 | `test_ops_workspace_access.WorkspaceApiTests`：2 项通过；注入一次、确定性派单、完整日志、审计归属与租户隔离 |
| 当前网关透传、静态文件与 API 鉴权 | `test_ops_gateway`、`test_ops_backend.OpsApiTests`：9 项通过 |
| 浏览器请求和幂等提交 | `web/tests/ops-client.test.mjs`：9 项通过，含新增无 Authorization 的读写检查 |
| TypeScript / Vite | `npm run build --prefix web` 通过 |
| Compose | `docker-compose --env-file .env.ops -f compose.ops.yaml --profile ai config --quiet` 通过 |
| Vite 开发代理 | `/me`、注入配置返回 200；无浏览器凭据的 POST 到达真实 API，并因缺少幂等键返回预期 400，没有生成工单 |

后端精确命令（测试使用 `ops_ui` 数据库下的临时 schema，不修改原物流数据）：

```sh
TMPDIR=/private/tmp PYTHONPATH=tests OPS_TEST_DATABASE_URL=postgresql://ops_ui:ops_ui_local_only@127.0.0.1:55440/ops_ui \
  .venv/bin/python -m unittest test_ops_workspace_access test_ops_gateway test_ops_backend.OpsApiTests -v
node --experimental-strip-types --test web/tests/ops-client.test.mjs
```

测试选择只覆盖这次改动及直接调用边界，没有运行整个物流/工单测试套件。免令牌代理和请求实现通过后保持不变；随后 Vite 配置改为显式保留 Host，专门验证开发代理并重新构建，客户端证据按未变的源码边界复用。

最终检查时，工作区另有物流清理正在修改网关及其测试，因此对当前文件再次运行上述后端检查，共 16 项通过。新增静态文件测试最初受到 macOS 默认临时目录符号链接影响，文件路径与根目录的比较返回 404；指定规范化的 `TMPDIR=/private/tmp` 后同组测试全部通过。未修改该并行工作中的网关或测试文件。

## 全新浏览器与真实模型

使用新的独立 Playwright 会话 `ops-direct-01a25a60`，未使用已有登录状态。`scripts/acceptance_ops_direct.js` 两阶段均通过：

1. `direct`：直接进入列表；四级按钮可用；清除模拟旧凭据后刷新仍正常；实际点击 P0；确认负责人、唯一 RCA 任务、13 条日志/3 个 span/1 条变更；刷新不重复；工作台访问失败及恢复；375px 布局。记录 28 次浏览器 API 请求，Authorization 头数量为 0。
2. `report`：读取该任务的真实模型报告、查看具体日志证据、通过界面接纳合成演练报告，确认正式结论作者为工作台身份，分析任务仍只有一个。此阶段所有浏览器请求同样不带 Authorization。

| 本次合成演练 | 实际结果 |
|---|---|
| 工单 | `478c84b0-467c-42f5-9852-06b61a55cd22`，P0，主责 alice |
| 注入 | `e1a201d2-e916-4696-b2ac-f249da8152a9` |
| RCA 任务 | `a6850ac7-8611-4ca8-b673-d40d05d66a58` |
| 模型 | 私有配置的真实 DeepSeek `deepseek-flash` |
| 结果 | succeeded，7 steps，49,671 累计 tokens，15 条引用证据全部来自本次注入 |
| 人工审阅 | accepted，结论版本 1，作者 admin；附有本机合成演练说明 |

token 数为后端累计计数，不是账单。本次确实执行模型调用，没有注入预制报告。未发送外部通知，也未将服务发布到外部环境。

## 证据与保留

- `output/ops-direct/{backend-tests,client-tests,build,compose-check}.log`。
- `output/ops-direct/backend-final-canonical-tmp-tests.log`：当前网关兼容性检查；前一次临时目录问题保留在 `backend-final-tests.log`。
- `output/ops-direct/browser-{direct,report}.log`、`real-model-result.json`、`dev-proxy-check.json`。
- `output/ops-direct/verification.json`：源码/构建哈希、私有配置检查与交付 commit。
- `output/playwright/ops-direct/`：直接进入列表、注入页面、手机布局和真实报告审阅截图。

旧版依靠手动登录的浏览器脚本保留为历史验收；当前入口用上述新脚本验证。本次未编辑或提交 `README.md`，并行物流清理的改动保留在工作区。私有 `.env.ops` 只追加了服务端工作台凭据，文件仍为 `0600`，不提交 Git。
