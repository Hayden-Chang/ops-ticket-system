// Playwright CLI run-code --filename=...; use ?check=injection, then ?check=results.
// Run against the isolated UI lab. The continuous real model worker starts between phases.
async (page) => {
  const base = new URL(page.url()).origin;
  const phase = new URL(page.url()).searchParams.get('check') || 'injection';
  const headers = { Authorization: 'Bearer ops-ui-admin-demo-token' };
  const assert = (value, text) => { if (!value) throw new Error(text); };
  const get = async path => { const response = await page.request.get(base + '/api/ops' + path, { headers }); assert(response.ok(), path + ' ' + response.status()); return response.json(); };
  const login = async token => {
    await page.getByRole('button', { name: '退出连接', exact: true }).click();
    await page.getByLabel('工单访问令牌', { exact: true }).fill(token);
    await page.getByRole('button', { name: '连接工单服务', exact: true }).click();
  };
  await page.setViewportSize({ width: 1440, height: 1050 });
  const checks = [];
  if (phase === 'injection') {
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    const before = await get('/injections');
    assert(before.items.length <= 16, 'Use a UI lab with at most 16 prior button injections');
    const previous = new Set(before.items.map(item => item.id));
    await page.evaluate(count => sessionStorage.setItem('ops.injection.baselineCount', String(count)), before.items.length);
    const cases = [];
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    let requests = 0;
    const routePattern = '**/api/ops/injections';
    await page.route(routePattern, async route => {
      if (route.request().method() !== 'POST') return route.continue();
      requests++;
      const response = await route.fetch();
      assert(response.ok(), 'P0 committed through actual gateway');
      await gate;
      await route.fulfill({ response });
    });
    const start = Date.now();
    try {
      await page.getByRole('button', { name: '注入 P0 工单', exact: true }).dblclick();
      await page.getByRole('button', { name: '正在注入…', exact: true }).waitFor();
      for (const button of await page.locator('.ops-injection-card button').all()) assert(await button.isDisabled(), 'All injection buttons disabled while pending');
    } finally { release(); }
    await page.getByRole('status').filter({ hasText: '已注入 P0' }).waitFor();
    await page.unroute(routePattern);
    assert(requests === 1, 'Double click sent one mutation');
    let current = await get('/injections');
    const p0 = current.items.find(item => !previous.has(item.id) && item.injection.priority === 'P0');
    assert(p0.incident.primary_operator_id === 'alice' && p0.tasks.length === 1 && p0.tasks[0].status === 'queued', 'P0 assigned before a model is running');
    cases.push(p0);
    const p0ElapsedMs = Date.now() - start;

    const keys = [];
    await page.route(routePattern, async route => {
      if (route.request().method() !== 'POST') return route.continue();
      keys.push(route.request().headers()['idempotency-key']);
      if (keys.length === 1) { const response = await route.fetch(); assert(response.ok(), 'P1 committed before response loss'); await route.abort('connectionfailed'); }
      else await route.continue();
    });
    try {
      await page.getByRole('button', { name: '注入 P1 工单', exact: true }).click();
      await page.getByRole('alert').filter({ hasText: '提交结果暂未确认' }).waitFor();
      await page.getByRole('button', { name: '注入 P1 工单', exact: true }).click();
      await page.getByRole('status').filter({ hasText: '已注入 P1' }).waitFor();
    } finally { await page.unroute(routePattern); }
    assert(keys.length === 2 && keys[0] === keys[1], 'Uncertain injection retry retains key');
    for (const priority of ['P2', 'P3']) {
      await page.getByRole('button', { name: '注入 ' + priority + ' 工单', exact: true }).click();
      await page.getByRole('status').filter({ hasText: '已注入 ' + priority }).waitFor();
    }
    current = await get('/injections');
    assert(current.items.length === before.items.length + 4, 'Exactly four new button-created incidents');
    for (const priority of ['P1', 'P2', 'P3']) cases.push(current.items.find(item => !previous.has(item.id) && item.injection.priority === priority));
    for (const item of cases) {
      assert(item.incident.priority === item.injection.priority, 'Actual priority matches requested ' + item.injection.priority);
      assert(item.incident.primary_operator_id === 'alice' && item.tasks.length === 1, 'Real owner and one analysis task');
      const data = await get('/injections/' + item.id);
      assert(data.logs.length === 13 && data.spans.length === 3 && data.changes.length === 1, 'Complete source data bundle');
      assert(data.logs.some(log => log.level === 'ERROR' && log.text.includes('\n  at ')), 'Error stack injected');
      assert(new Set(data.spans.map(span => span.trace_id)).size === 1, 'Cross-service spans share trace ID');
      assert(data.logs.some(log => log.trace_id === null) && data.logs.some(log => log.trace_id?.endsWith('-other')), 'Background and other request logs retained');
    }
    await page.evaluate(value => sessionStorage.setItem('ops.injection.cases', JSON.stringify(value)), cases);
    const row = page.locator('[data-injection-id="' + p0.id + '"]');
    await row.getByRole('button', { name: '查看注入日志', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '本次注入的日志与链路', exact: true });
    await dialog.getByRole('heading', { name: '完整日志（13 条记录）', exact: true }).waitFor();
    assert(await dialog.locator('.ops-injected-logs article').count() === 13, 'All injected logs visible before AI');
    assert((await dialog.innerText()).includes('DatabasePoolTimeout'), 'Raw stack visible');
    await page.screenshot({ path: 'output/playwright/ops-injection/02-source-logs.png' });
    await dialog.getByRole('button', { name: '关闭日志', exact: true }).click();
    await page.reload();
    await page.getByRole('button', { name: '注入 P0 工单', exact: true }).waitFor();
    await page.locator('[data-injection-id="' + p0.id + '"]').waitFor();
    assert((await get('/injections')).items.length === before.items.length + 4, 'Reload restores history without creating another task');
    await page.evaluate(() => window.scrollTo(0,0));
    await page.screenshot({ path: 'output/playwright/ops-injection/01-four-buttons.png', fullPage: true });
    await page.setViewportSize({ width: 375, height: 812 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'No mobile page overflow');
    await page.getByRole('button', { name: '注入 P2 工单', exact: true }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: 'output/playwright/ops-injection/03-mobile.png', fullPage: true });
    await page.setViewportSize({ width: 1440, height: 1050 });
    const options = await get('/injection-options');
    await page.route('**/api/ops/injection-options', route => route.fulfill({ status:200, contentType:'application/json', body:JSON.stringify({...options, services:[]}) }));
    await page.reload();
    await page.getByText('请先登记一个可用服务，再注入演练工单。', { exact:true }).waitFor();
    for (const button of await page.locator('.ops-injection-card button').all()) assert(await button.isDisabled(), 'Missing service cannot submit');
    await page.unroute('**/api/ops/injection-options');
    await page.reload();
    await page.getByRole('button', { name:'注入 P0 工单', exact:true }).waitFor();
    await login('ops-ui-alice-demo-token');
    await page.getByText('注入需要管理员或调度员权限', { exact:true }).waitFor();
    assert(await page.locator('.ops-injection-card button').count() === 0, 'Responder has no injection controls');
    await login('ops-ui-admin-demo-token');
    await page.getByRole('button', { name:'注入 P0 工单', exact:true }).waitFor();
    checks.push('four priority buttons', 'P0 dispatch before AI', 'pending double-click guard', 'lost response idempotent retry', 'four complete log/trace/change bundles', 'raw log dialog', 'reload history', '375px layout', 'no-service empty state', 'role boundary');
    return { phase, checks, p0ElapsedMs, cases:cases.map(item=>({priority:item.injection.priority,id:item.id,incident_id:item.incident.id,task_id:item.tasks[0].id})) };
  }
  assert(phase === 'results', 'Unknown phase');
  const cases = await page.evaluate(() => JSON.parse(sessionStorage.getItem('ops.injection.cases') || 'null'));
  assert(cases?.length === 4, 'Run the injection phase first');
  const results = [];
  for (const item of cases) {
    const task = await get('/ai-tasks/' + item.tasks[0].id);
    assert(task.status === 'succeeded', item.injection.priority + ' real model task not succeeded: ' + task.status);
    const report = await get('/reports/' + task.result_id);
    assert(report.body.hypotheses.length > 0 && report.evidence.length > 0, 'Supported hypotheses require actual evidence');
    assert(report.evidence.every(line => line.body.record_id.startsWith(item.id + ':')), 'No neighboring injection used as root evidence');
    await page.goto(base + '/?check=results#/ops/' + item.incident.id);
    await page.getByRole('region', { name:'AI 分析报告', exact:true }).waitFor();
    assert(await page.getByRole('button', { name:'接纳分析', exact:true }).isVisible(), 'Generated report can be reviewed');
    assert(await page.locator('.ops-evidence-link').count() > 0, 'Generated evidence links rendered');
    results.push({ priority:item.injection.priority,task_id:task.id,status:task.status,steps:task.step_count,tokens:task.token_count,evidence_lines:report.evidence.length });
  }
  await page.screenshot({ path:'output/playwright/ops-injection/04-real-p3-analysis.png',fullPage:true });
  await page.getByRole('navigation', { name:'工单功能',exact:true }).getByRole('link', { name:'工单注入',exact:true }).click();
  await page.getByRole('button', { name:'注入 P0 工单',exact:true }).waitFor();
  await page.getByRole('button', { name:'刷新注入记录',exact:true }).click();
  await page.getByText('根因分析 · 分析完成', { exact:true }).first().waitFor();
  const baseline = await page.evaluate(() => Number(sessionStorage.getItem('ops.injection.baselineCount')));
  assert((await get('/injections')).items.length === baseline + 4, 'Read progress and report never retrigger');
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({ path:'output/playwright/ops-injection/05-completed.png',fullPage:true });
  return {phase,checks:['four real model reports','same-injection evidence only','review controls available','read-only progress'],results};
}
