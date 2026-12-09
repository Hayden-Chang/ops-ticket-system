// Run with playwright-cli run-code --filename=... after inspecting the page snapshot.
// ?check=queue|review|boundaries|resume|recovered|checks selects a bounded acceptance campaign.
async (page) => {
  const base = new URL(page.url()).origin;
  const phase = new URL(page.url()).searchParams.get('check') || 'queue';
  const token = 'ops-ui-alice-demo-token';
  const headers = { Authorization: 'Bearer ' + token };
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const get = async path => {
    const response = await page.request.get(base + '/api/ops' + path, { headers });
    assert(response.ok(), 'Read failed: ' + path + ' ' + response.status()); return response.json();
  };
  const cases = (await get('/incidents?limit=200')).items;
  const rewrite = cases.find(item => item.summary === '支付接口错误率持续升高');
  const accept = cases.find(item => item.summary === '支付回调出现数据库连接超时');
  const noEvidence = cases.find(item => item.summary === '查询接口延迟升高，待补充日志');
  const routing = cases.find(item => item.service === 'refund-gateway');
  assert(rewrite && accept && noEvidence && routing, 'Run the isolated UI lab seed first');
  const go = async id => { await page.goto(base + '/?check=' + phase + '#/ops' + (id ? '/' + id : '')); };
  const login = async value => {
    const exit = page.getByRole('button', { name: '退出连接' });
    if (await exit.isVisible()) await exit.click();
    await page.getByRole('textbox', { name: '工单访问令牌' }).fill(value);
    await page.getByRole('button', { name: '连接工单服务', exact: true }).click();
  };
  await page.setViewportSize({ width: 1440, height: 1050 });
  const results = [];
  if (phase === 'queue') {
    await go();
    await page.getByRole('heading', { name: '工单列表', exact: false }).waitFor();
    await login('invalid-demo-credential');
    await page.getByRole('alert').filter({ hasText: '登录凭据已失效' }).waitFor();
    await login(token);
    await page.locator('.ops-table tbody tr').first().waitFor();
    assert(await page.title() === 'Assignment · 运维工单', 'Operations page title');
    assert(await page.locator('.ops-table tbody tr').count() === 20, 'First page has 20 actual records');
    await page.getByRole('button', { name: '下一页', exact: true }).click();
    await page.getByText('第 2 页', { exact: true }).waitFor();
    await page.locator('.ops-table tbody tr').first().waitFor();
    assert(await page.locator('.ops-table tbody tr').count() === 5, 'Second page follows backend cursor');
    await page.getByRole('combobox', { name: '优先级', exact: true }).selectOption('P0');
    await page.getByRole('link', { name: rewrite.summary, exact: true }).waitFor();
    assert(await page.locator('.ops-table tbody tr').count() === 1, 'Priority filter resets pagination');
    await page.screenshot({ path: 'output/playwright/ops-ui/01-list.png', fullPage: true });
    await page.getByRole('link', { name: rewrite.summary, exact: true }).click();
    await page.getByRole('heading', { name: rewrite.summary }).waitFor();
    await page.getByRole('region', { name: '工单分派', exact: true }).getByText('林知夏', { exact: true }).waitFor();
    const before = await get('/incidents/' + rewrite.id);
    assert(before.tasks.length === 1 && before.tasks[0].status === 'queued', 'P0 already assigned before any AI runs');
    await page.getByRole('button', { name: '确认接单', exact: true }).click();
    await page.getByRole('status').filter({ hasText: '已确认接单' }).waitFor();
    await page.getByRole('button', { name: '刷新分析进度' }).click();
    await page.reload();
    await page.getByRole('heading', { name: rewrite.summary }).waitFor();
    assert((await get('/incidents/' + rewrite.id)).tasks.length === 1, 'Read refresh and reload never schedule analysis');
    await page.getByRole('button', { name: '暂停自动更新' }).waitFor();
    await page.getByRole('button', { name: '暂停自动更新' }).click();
    await page.getByText(/自动更新已暂停/).waitFor();
    await page.getByRole('button', { name: '恢复自动更新' }).click();
    await page.screenshot({ path: 'output/playwright/ops-ui/02-p0-queued.png', fullPage: true });
    results.push('invalid credential', 'verified identity', 'cursor pagination', 'priority filter resets cursor', 'P0 acknowledgement before AI', 'refresh/reload do not retrigger', 'pause/resume observation');
  } else if (phase === 'review') {
    await go(rewrite.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor({ timeout: 45000 });
    const before = await get('/incidents/' + rewrite.id);
    const task = before.tasks.find(task => task.kind === 'rca');
    const original = await get('/reports/' + task.result_id);
    assert(original.evidence.length > 0, 'Real model report has actual evidence');
    await page.locator('.ops-evidence-link').filter({ hasText: 'pay-api' }).first().click();
    const evidence = page.getByRole('dialog', { name: '日志证据' });
    await evidence.getByRole('heading', { name: '引用原文' }).waitFor();
    assert(await evidence.locator('.ops-log-context').count() === 1, 'Retrieved before/after logs are shown');
    assert((await evidence.innerText()).includes('connection_pool active=100 idle=0'), 'INFO context retained');
    assert((await evidence.innerText()).includes('another-request'), 'Other request context distinguished');
    assert(await page.evaluate(() => window.opsInjected) === undefined, 'Untrusted log text is never executed');
    await page.screenshot({ path: 'output/playwright/ops-ui/04-evidence.png', fullPage: true });
    await evidence.getByRole('button', { name: '关闭证据', exact: true }).click();
    await page.locator('.ops-steps li details').first().locator('summary').first().click();
    assert(await page.locator('.ops-step-content').first().isVisible(), 'Investigation steps expandable');
    await page.getByRole('button', { name: '不接纳并改写', exact: true }).click();
    const editor = page.getByRole('dialog', { name: '不接纳并改写' });
    await editor.getByRole('textbox', { name: '根因分析', exact: true }).fill('人工复核：数据库连接额度耗尽，连接持有原因仍待排查。');
    await editor.getByRole('textbox', { name: '处理方式', exact: true }).fill('核查连接来源和长事务，评估限流后经审批处理。');
    await editor.getByRole('textbox', { name: '不接纳原因', exact: true }).fill('保留直接证据，修正过强的因果表述。');
    await page.screenshot({ path: 'output/playwright/ops-ui/05-rewrite.png', fullPage: true });
    await editor.getByRole('button', { name: '保存人工结论', exact: true }).click();
    await editor.waitFor({ state: 'hidden' });
    await page.getByRole('region', { name: '正式处理结论' }).getByText('人工结论', { exact: true }).waitFor();
    const after = await get('/incidents/' + rewrite.id);
    assert(after.conclusion_version === 1 && after.conclusions[0].origin === 'manual', 'Manual conclusion written');
    assert(after.tasks.length === 1, 'Review does not create another task');
    const kept = await get('/reports/' + task.result_id);
    assert(JSON.stringify(kept.body) === JSON.stringify(original.body) && kept.review_status === 'rejected', 'Original AI report preserved');
    await page.screenshot({ path: 'output/playwright/ops-ui/06-manual-conclusion.png', fullPage: true });

    await go(accept.id);
    await page.getByRole('button', { name: '接纳分析', exact: true }).waitFor({ timeout: 45000 });
    const accepting = await get('/incidents/' + accept.id);
    const reportId = accepting.tasks.find(task => task.kind === 'rca').result_id;
    const pattern = '**/api/ops/reports/' + reportId + '/reviews';
    let lost = false; const keys = [];
    await page.route(pattern, async route => {
      keys.push(route.request().headers()['idempotency-key']);
      if (!lost) { lost = true; const committed = await route.fetch(); assert(committed.ok(), 'First request committed before losing response'); await route.abort('connectionfailed'); }
      else await route.continue();
    });
    try {
      await page.getByRole('button', { name: '接纳分析', exact: true }).click();
      const acceptDialog = page.getByRole('dialog', { name: '接纳 AI 分析' });
      await acceptDialog.getByRole('button', { name: '确认接纳', exact: true }).click();
      await acceptDialog.getByText(/提交结果暂未确认/).waitFor();
      await acceptDialog.getByRole('button', { name: '确认接纳', exact: true }).click();
      await acceptDialog.waitFor({ state: 'hidden' });
      assert(keys.length === 2 && keys[0] === keys[1], 'Safe retry reuses submission key');
    } finally { await page.unroute(pattern); }
    const accepted = await get('/incidents/' + accept.id);
    assert(accepted.conclusion_version === 1 && accepted.conclusions[0].origin === 'accepted_ai', 'Accept created exactly one conclusion');
    assert(accepted.status === 'open' && accepted.tasks.length === 1, 'Accept neither closes incident nor reruns AI');
    results.push('real report evidence', 'cross-request INFO/WARN context', 'untrusted log escaping', 'step inspection', 'reject + rewrite', 'immutable AI original', 'accept + lost-response idempotent retry');
  } else if (phase === 'boundaries') {
    await go(rewrite.id);
    await page.getByRole('button', { name: '补充人工结论', exact: true }).click();
    const editor = page.getByRole('dialog', { name: '填写人工结论' });
    await editor.getByRole('textbox', { name: '根因分析', exact: true }).fill('保留的人工草稿：等待数据库连接来源确认。');
    await editor.getByRole('textbox', { name: '处理方式', exact: true }).fill('继续排查并补充变更记录。');
    const current = await get('/incidents/' + rewrite.id);
    const concurrent = await page.request.post(base + '/api/ops/incidents/' + rewrite.id + '/conclusions', {
      headers: { ...headers, 'Idempotency-Key': 'ui-concurrent-' + Date.now() }, data: { expected_conclusion_version: current.conclusion_version, root_cause: '其他处理人补充的调查信息', handling: '已记录新的连接观测', reason: '并发冲突验收' },
    });
    assert(concurrent.ok(), 'Concurrent conclusion saved');
    await editor.getByRole('button', { name: '保存人工结论', exact: true }).click();
    await editor.getByText(/工单或结论已更新/).waitFor();
    assert(await editor.getByRole('textbox', { name: '根因分析', exact: true }).inputValue() === '保留的人工草稿：等待数据库连接来源确认。', 'Conflict retains draft');
    await editor.getByRole('button', { name: '载入最新版本，保留输入' }).click();
    await editor.getByText(/已载入结论版本/).waitFor();
    await editor.getByRole('button', { name: '保存人工结论', exact: true }).click();
    await editor.waitFor({ state: 'hidden' });
    assert((await get('/incidents/' + rewrite.id)).conclusion_version === current.conclusion_version + 2, 'Explicit rebase preserves both conclusions');
    await go(noEvidence.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor({ timeout: 45000 });
    await page.getByText(/现有日志不足以支持根因判断/).waitFor();
    assert(await page.locator('.ops-hypothesis').count() === 0, 'No fabricated root cause in empty evidence case');
    await go(routing.id);
    await page.getByRole('heading', { name: routing.summary }).waitFor();
    const routeIncident = await get('/incidents/' + routing.id);
    const routingTask = routeIncident.tasks.find(task => task.kind === 'routing');
    await page.getByRole('combobox', { name: '查看分析任务', exact: true }).selectOption(routingTask.id);
    await page.getByRole('heading', { name: '路由建议', exact: true }).waitFor({ timeout: 45000 });
    await page.getByText(/尚未开启自动路由/).waitFor();
    assert((await get('/incidents/' + routing.id)).primary_operator_id === 'triager', 'Suggestion does not overwrite fallback');
    await page.screenshot({ path: 'output/playwright/ops-ui/07-routing.png', fullPage: true });

    await go(rewrite.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    await page.route('**/api/ops/incidents/' + rewrite.id, route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ code: 'DATABASE_UNAVAILABLE' }) }));
    await page.getByRole('button', { name: '刷新详情', exact: true }).click();
    await page.getByText('更新中断，当前显示上次成功读取的数据。').waitFor();
    assert(await page.getByRole('heading', { name: rewrite.summary }).isVisible(), 'Read failure retains existing content');
    await page.unroute('**/api/ops/incidents/' + rewrite.id);
    await page.getByRole('button', { name: '刷新详情', exact: true }).click();
    await page.getByText('更新中断，当前显示上次成功读取的数据。').waitFor({ state: 'hidden' });
    await page.setViewportSize({ width: 375, height: 812 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.getByRole('region', { name: 'AI 分析', exact: true }).scrollIntoViewIfNeeded();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'No page overflow at 375px');
    await page.screenshot({ path: 'output/playwright/ops-ui/08-mobile.png', fullPage: true });
    await page.setViewportSize({ width: 812, height: 375 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'No page overflow in landscape');
    await page.setViewportSize({ width: 1440, height: 1050 });
    await login('ops-ui-bob-demo-token');
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    assert(await page.getByRole('button', { name: '补充人工结论', exact: true }).count() === 0, 'Non-owner responder cannot edit');
    await login('ops-ui-viewer-demo-token');
    await page.getByText('当前为工单只读权限', { exact: true }).waitFor();
    assert(await page.getByRole('button', { name: '补充人工结论', exact: true }).count() === 0, 'Viewer cannot edit');
    await login(token);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    assert((await get('/incidents/' + rewrite.id)).tasks.length === 1, 'Boundary checks never create extra AI tasks');
    results.push('version conflict + retained draft + explicit reload', 'insufficient evidence', 'real routing suggestion', 'read error recovery', '375px portrait and landscape', 'non-owner and viewer permissions');
  } else if (phase === 'resume') {
    await go(routing.id);
    await page.getByRole('heading', { name: routing.summary }).waitFor();
    await login('ops-ui-admin-demo-token');
    await page.getByRole('button', { name: '恢复本次分析', exact: true }).waitFor();
    const before = await get('/incidents/' + routing.id);
    const failed = await get('/ai-tasks/' + before.tasks.filter(task => task.kind === 'rca').at(-1).id);
    assert(failed.status === 'failed' && failed.step_count > 0, 'A real interrupted investigation has durable steps');
    await page.evaluate(value => sessionStorage.setItem('ops-ui.recovery-checkpoint', JSON.stringify(value)), {
      id: failed.id, session: failed.session_id, epoch: failed.run_epoch, steps: failed.step_count, tasks: before.tasks.length, revision: failed.revision,
    });
    await page.getByRole('button', { name: '恢复本次分析', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '恢复本次分析', exact: true });
    await dialog.getByRole('button', { name: '确认恢复', exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
    const recovering = await get('/ai-tasks/' + failed.id);
    assert(recovering.status === 'recovering' && recovering.session_id === failed.session_id, 'Resume schedules the same task and session');
    await page.reload();
    await page.getByRole('heading', { name: routing.summary }).waitFor();
    assert((await get('/incidents/' + routing.id)).tasks.length === before.tasks.length, 'Resume plus reload creates no additional task');
    await page.screenshot({ path: 'output/playwright/ops-ui/09-recovering.png', fullPage: true });
    results.push('real interrupted task visible', 'explicit resume retains task and session', 'reload does not duplicate recovery');
  } else if (phase === 'recovered') {
    await go(routing.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    const checkpoint = await page.evaluate(() => JSON.parse(sessionStorage.getItem('ops-ui.recovery-checkpoint') || 'null'));
    assert(checkpoint, 'Resume phase must have completed first');
    const recovered = await get('/ai-tasks/' + checkpoint.id);
    assert(['succeeded', 'insufficient_evidence'].includes(recovered.status), 'Resumed real model investigation completed');
    assert(recovered.session_id === checkpoint.session && recovered.run_epoch === checkpoint.epoch + 1 && recovered.step_count >= checkpoint.steps, 'Recovery preserves identity and cumulative progress');
    await page.getByRole('button', { name: '重新分析', exact: true }).click();
    const create = page.getByRole('dialog', { name: '发起新的根因分析', exact: true });
    await create.getByRole('button', { name: '确认开始分析', exact: true }).click();
    await create.waitFor({ state: 'hidden' });
    const revised = await get('/incidents/' + routing.id);
    const second = revised.tasks.find(task => task.kind === 'rca' && task.revision === checkpoint.revision + 1);
    assert(revised.tasks.length === checkpoint.tasks + 1 && second.status === 'queued', 'Only explicit reanalysis creates the next revision');
    await page.getByRole('button', { name: '停止分析', exact: true }).click();
    const cancel = page.getByRole('dialog', { name: '停止当前分析', exact: true });
    await cancel.getByRole('button', { name: '确认停止', exact: true }).click();
    await cancel.waitFor({ state: 'hidden' });
    assert((await get('/ai-tasks/' + second.id)).status === 'cancelled', 'Queued next revision is cancelled');
    await page.getByRole('combobox', { name: '查看分析任务', exact: true }).selectOption(recovered.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    assert((await get('/reports/' + recovered.result_id)).id === recovered.result_id, 'Original report remains available after new revision');
    await page.screenshot({ path: 'output/playwright/ops-ui/10-recovered.png', fullPage: true });
    await login(token);
    await go(rewrite.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    await page.screenshot({ path: 'output/playwright/ops-ui/11-workspace.png', fullPage: true });
    results.push('real model resumed the same session', 'cumulative progress preserved', 'explicit new revision', 'cancel queued task', 'previous report retained');
  } else if (phase === 'checks') {
    await go();
    await page.locator('.ops-table tbody tr').first().waitFor();
    await page.getByRole('combobox', { name: '工单状态', exact: true }).selectOption('closed');
    await page.getByText('当前没有匹配的工单', { exact: true }).waitFor();
    assert(await page.locator('.ops-table tbody tr').count() === 0, 'Empty filter does not show stale records');
    await go(noEvidence.id);
    await page.getByRole('button', { name: '接纳分析', exact: true }).waitFor();
    const current = await get('/incidents/' + noEvidence.id);
    const reportId = current.tasks.find(task => task.kind === 'rca').result_id;
    const pattern = '**/api/ops/reports/' + reportId + '/reviews';
    const keys = [];
    await page.route(pattern, async route => {
      keys.push(route.request().headers()['idempotency-key']);
      if (keys.length === 1) { const response = await route.fetch(); assert(response.ok(), 'Review committed'); await route.abort('connectionfailed'); }
      else await route.continue();
    });
    try {
      await page.getByRole('button', { name: '接纳分析', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: '接纳 AI 分析', exact: true });
      await dialog.getByRole('button', { name: '确认接纳', exact: true }).click();
      await dialog.getByText(/提交结果暂未确认/).waitFor();
      await dialog.getByRole('button', { name: '确认接纳', exact: true }).click();
      await dialog.waitFor({ state: 'hidden' });
    } finally { await page.unroute(pattern); }
    const after = await get('/incidents/' + noEvidence.id);
    assert(keys.length === 2 && keys[0] === keys[1], 'Final build preserves uncertain submission identity');
    assert(after.conclusion_version === current.conclusion_version + 1 && after.tasks.length === current.tasks.length, 'Single conclusion without extra analysis');
    assert(after.conclusions[0].root_cause.startsWith('根因未确定'), 'Accepting gaps never fabricates a cause');
    await page.getByRole('button', { name: '刷新分析进度' }).click();
    await page.reload();
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    assert((await get('/incidents/' + noEvidence.id)).tasks.length === current.tasks.length, 'Final build refresh remains read-only');
    await go(rewrite.id);
    await page.getByRole('region', { name: 'AI 分析报告', exact: true }).waitFor();
    results.push('empty filtered list', 'final-build lost-response idempotency', 'insufficient-evidence acceptance retains uncertainty', 'refresh never creates analysis');
  } else throw new Error('Unknown check phase');
  return { phase, passed: results, url: page.url() };
}
