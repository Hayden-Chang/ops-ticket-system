// Playwright CLI run-code --filename=scripts/acceptance_ops_only.js against the isolated UI lab.
async (page) => {
  const base = new URL(page.url()).origin;
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const requests = [];
  const errors = [];
  const observe = request => {
    const url = new URL(request.url());
    if (url.origin === base && url.pathname.startsWith('/api/')) requests.push({ method: request.method(), path: url.pathname });
  };
  const onError = error => errors.push(error.message);
  page.on('request', observe);
  page.on('pageerror', onError);
  const checks = [];
  const nav = page.getByRole('navigation', { name: '工单功能', exact: true });
  const get = async path => {
    const response = await page.request.get(base + '/api/ops' + path, { headers: { Authorization: 'Bearer ops-ui-admin-demo-token' } });
    assert(response.ok(), path + ' returned ' + response.status());
    return response.json();
  };
  try {
    await page.setViewportSize({ width: 1440, height: 1050 });
    await page.goto(base + '/');
    await nav.getByRole('link', { name: '工单列表', exact: true }).waitFor();
    await page.getByRole('button', { name: '退出连接', exact: true }).or(page.getByRole('button', { name: '连接工单服务', exact: true })).waitFor();
    if (await page.getByRole('button', { name: '退出连接', exact: true }).isVisible()) await page.getByRole('button', { name: '退出连接', exact: true }).click();
    await page.getByLabel('工单访问令牌', { exact: true }).fill('ops-ui-admin-demo-token');
    await page.getByRole('button', { name: '连接工单服务', exact: true }).click();
    await page.getByRole('combobox', { name: '优先级', exact: true }).waitFor();
    assert(new URL(page.url()).hash === '#/ops', 'Root defaults to the incident list');
    assert(await page.title() === 'Assignment · 运维工单', 'Operations document title');
    assert(JSON.stringify(await nav.getByRole('link').allTextContents()) === JSON.stringify(['工单列表', '工单注入']), 'Exactly two operations navigation links');
    assert(!/物流|运单|国家流程|组织与规则|漏分配|分配冲突/.test(await page.locator('body').innerText()), 'No logistics content remains in the shell');
    await page.getByRole('status', { name: '工单服务就绪', exact: true }).waitFor();
    await page.screenshot({ path: 'output/playwright/ops-only/01-list.png' });
    checks.push('root and authenticated list', 'operations-only navigation and health');

    for (const path of ['shipments/old-id?status=archived', 'flows', 'rules/old-id?rematch=1', 'inbox', 'missing/old-id', 'conflicts', 'unknown', 'ops/inject/extra']) {
      await page.goto(base + '/#/' + path);
      await page.getByRole('combobox', { name: '优先级', exact: true }).waitFor();
      assert(new URL(page.url()).hash === '#/ops', 'Retired or invalid route normalized: ' + path);
    }
    checks.push('retired and malformed URL fallback');

    await nav.getByRole('link', { name: '工单注入', exact: true }).click();
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    assert(await nav.getByRole('link', { name: '工单注入', exact: true }).getAttribute('aria-current') === 'page', 'Injection navigation is active');
    for (const priority of ['P0', 'P1', 'P2', 'P3']) assert(await page.getByRole('button', { name: '注入 ' + priority + ' 工单', exact: true }).isEnabled(), 'Injection button remains enabled: ' + priority);
    const before = await get('/injections');
    const item = before.items.find(item => item.injection.priority === 'P0' && item.tasks.some(task => task.kind === 'rca' && task.status === 'succeeded'));
    assert(item, 'Requires an existing completed P0 injection from the real-model lab');
    const row = page.locator('[data-injection-id="' + item.id + '"]');
    await row.getByRole('button', { name: '查看注入日志', exact: true }).click();
    const logs = page.getByRole('dialog', { name: '本次注入的日志与链路', exact: true });
    await logs.getByRole('heading', { name: '完整日志（13 条记录）', exact: true }).waitFor();
    assert(await logs.locator('.ops-injected-logs article').count() === 13, 'All source logs remain visible');
    await logs.getByRole('button', { name: '关闭日志', exact: true }).click();
    await row.getByRole('link', { name: '查看工单与分析', exact: true }).click();
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    assert(await nav.getByRole('link', { name: '工单列表', exact: true }).getAttribute('aria-current') === 'page', 'Incident details select the incident section');
    const detailURL = page.url();
    await page.reload();
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    assert(page.url() === detailURL, 'Incident deep link survives reload');
    await page.locator('.ops-evidence-link').first().click();
    const evidence = page.getByRole('dialog', { name: '日志证据', exact: true });
    await evidence.locator('.ops-log-highlight').waitFor();
    assert((await evidence.locator('.ops-log-highlight').innerText()).length > 0, 'Saved report evidence renders');
    await page.screenshot({ path: 'output/playwright/ops-only/02-evidence.png' });
    await evidence.getByRole('button', { name: '关闭证据', exact: true }).click();
    await page.getByRole('button', { name: '不接纳并改写', exact: true }).click();
    const editor = page.getByRole('dialog', { name: '不接纳并改写', exact: true });
    await editor.getByRole('textbox', { name: '根因分析', exact: true }).fill('检查工作台布局时的未提交草稿');
    await editor.getByRole('textbox', { name: '处理方式', exact: true }).fill('本次仅验证编辑窗口，不提交结论。');
    await page.screenshot({ path: 'output/playwright/ops-only/03-review.png' });
    await editor.getByRole('button', { name: '取消', exact: true }).click();
    checks.push('injection controls and 13 source logs', 'detail deep link and real evidence', 'review editor');

    await nav.getByRole('link', { name: '工单注入', exact: true }).click();
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    await page.goBack();
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    await page.goForward();
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    for (const viewport of [{ width: 375, height: 812 }, { width: 812, height: 375 }]) {
      await page.setViewportSize(viewport);
      await page.evaluate(() => window.scrollTo(0, 0));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'No page overflow at ' + viewport.width);
      for (const link of await nav.getByRole('link').all()) assert((await link.boundingBox()).height >= 44, 'Navigation touch target');
      await page.screenshot({ path: 'output/playwright/ops-only/mobile-' + viewport.width + '.png' });
    }
    checks.push('browser back and forward', 'portrait and landscape layout');

    await page.setViewportSize({ width: 1440, height: 1050 });
    await page.route('**/api/ops/health', route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ ready: false }) }));
    await page.reload();
    await page.getByRole('status').filter({ hasText: '部分服务受限' }).waitFor();
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    await page.unroute('**/api/ops/health');
    await page.reload();
    await page.getByRole('status', { name: '工单服务就绪', exact: true }).waitFor();
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: 'output/playwright/ops-only/04-injection.png' });
    checks.push('operations health unavailable and recovery');
    assert(requests.length > 0 && requests.every(request => request.path.startsWith('/api/ops/')), 'Browser never requests logistics APIs');
    assert(requests.every(request => request.method === 'GET'), 'Viewing and navigation do not mutate incidents');
    assert((await get('/injections')).items.length === before.items.length, 'No injection created by navigation');
    assert(errors.length === 0, errors.join('\n'));
    return { checks, apiRequests: requests.length, logisticsRequests: 0, mutations: 0, browserErrors: errors, incident: item.incident.id };
  } finally {
    page.off('request', observe);
    page.off('pageerror', onError);
    await page.unroute('**/api/ops/health');
  }
}
