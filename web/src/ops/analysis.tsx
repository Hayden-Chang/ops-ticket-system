import { Activity, BookOpen, Check, ChevronRight, FileSearch, GitBranch, History, ListChecks, Pause, Play, RefreshCw, RotateCcw, Square, Terminal, XCircle } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ConfirmAction, dateTime, Empty, ErrorNotice, Loading, Modal } from '../ui';
import { OpsClient } from './client';
import { duration, evidenceContext, groupSteps, mergeEvents, recoveryAvailable, stages, taskLabels, terminal, toolLabels } from './domain';
import { useOpsMutation, useOpsQuery } from './hooks';
import type { Directory } from './index';
import type { ReviewMode } from './incident';
import type { Evidence, Incident, Proposal, Report, Task, TaskEvent, TaskSummary } from './types';

interface AnalysisProps {
  client: OpsClient; incident: Incident; directory: Directory; allowed: boolean; generation: number; changed: () => void;
  review: (mode: ReviewMode, report: Report) => void;
}
export function AnalysisPanel(props: AnalysisProps) {
  const { client, incident, allowed } = props;
  const [selection, setSelection] = useState('');
  const [confirm, setConfirm] = useState(false);
  const tasks = incident.tasks || [];
  const selected = tasks.find(task => task.id === selection) || tasks.filter(task => task.kind === 'rca').at(-1) || tasks.at(-1);
  const hasRunning = tasks.some(task => task.kind === 'rca' && !terminal(task.status));
  const canCreate = allowed && ['open', 'in_progress'].includes(incident.status) && !hasRunning;
  const request = useOpsMutation(client);
  return <section className="panel ops-analysis" aria-label="AI 分析">
    <div className="section-bar"><h2><Activity size={19} />AI 分析</h2>
      {canCreate && <button className="button secondary" onClick={() => setConfirm(true)}><RotateCcw size={15} />{tasks.some(task => task.kind === 'rca') ? '重新分析' : '开始分析'}</button>}</div>
    {tasks.length > 0 && <div className="ops-task-picker"><label>查看分析任务<select value={selected?.id || ''} onChange={event => setSelection(event.target.value)}>
      {[...tasks].reverse().map(task => <option key={task.id} value={task.id}>{task.kind === 'rca' ? '根因分析' : '路由分析'} · 第 {task.revision} 次 · {taskLabels[task.status]}</option>)}</select></label></div>}
    {selected ? <TaskActivity key={selected.id} {...props} taskId={selected.id} /> : <Empty title="尚无 AI 分析任务" body="工单分派和处理不依赖 AI。需要调查时可显式开始分析。" />}
    {confirm && <ConfirmAction title="发起新的根因分析" description="使用当前告警信息创建一次新的分析。此前报告、日志证据和人工结论会保留。" action="确认开始分析" danger={false} close={() => setConfirm(false)}
      confirm={async () => {
        const revision = Math.max(0, ...tasks.filter(task => task.kind === 'rca').map(task => task.revision)) + 1;
        const task = await request.run<TaskSummary>('/incidents/' + incident.id + '/ai-tasks', { kind: 'rca', revision });
        if (task) setSelection(task.id);
        props.changed();
      }} />}
  </section>;
}

function TaskActivity({ client, taskId, directory, incident, allowed, generation, changed, review }: AnalysisProps & { taskId: string }) {
  const history = useRef<TaskEvent[]>([]);
  const [paused, setPaused] = useState(false);
  const [evidence, setEvidence] = useState<Evidence>();
  const [control, setControl] = useState<'resume' | 'cancel'>();
  const action = useOpsMutation(client);
  const load = useCallback(async (signal: AbortSignal) => {
    const task = await client.get<Task>('/ai-tasks/' + taskId, signal);
    let after = history.current.at(-1)?.seq ?? -1;
    let events = history.current;
    // Bound each refresh, then continue from the durable cursor on the next one.
    for (let page = 0; page < 5; page++) {
      const result = await client.get<{ items: TaskEvent[]; next: number }>(`/ai-tasks/${taskId}/events?after=${after}&limit=200`, signal);
      events = mergeEvents(events, result.items);
      if (result.items.length < 200 || result.next <= after) break;
      after = result.next;
    }
    history.current = events;
    const report = task.kind === 'rca' && task.result_id ? await client.get<Report>('/reports/' + task.result_id, signal) : undefined;
    const proposal = task.kind === 'routing' && task.result_id ? await client.get<Proposal>('/proposals/' + task.result_id, signal) : undefined;
    return { task, events, report, proposal };
  }, [client, taskId]);
  const state = useOpsQuery(load, paused ? 0 : 2000);
  useEffect(() => { state.refresh(); }, [generation, state.refresh]);
  if (!state.data) return <div className="ops-card-body"><ErrorNotice error={state.error} />{state.loading ? <Loading /> : <button className="button secondary" onClick={state.refresh}>重新读取分析</button>}</div>;
  const { task, events, report, proposal } = state.data;
  const done = terminal(task.status);
  return <>
    <div className="ops-analysis-progress">
      <div className="ops-progress-title"><span className={'ops-status-icon ' + (done ? 'done' : 'active')}>{task.status === 'failed' ? <XCircle size={21} /> : done ? <Check size={21} /> : <Activity size={21} />}</span>
        <div><strong>{stages[task.progress.stage] || taskLabels[task.status]}</strong><p>{task.step_count} steps · 已用时 {duration(task.progress.elapsed_seconds)}{task.run_epoch > 1 ? ` · 第 ${task.run_epoch - 1} 次恢复` : ''}</p></div>
        <span className={'pill ' + (task.status === 'failed' || task.status === 'insufficient_evidence' ? 'amber' : done ? 'mint' : 'blue')}>{taskLabels[task.status]}</span></div>
      <div className="ops-live-line"><small>{state.error ? '更新中断 · 保留上次数据' : paused ? '自动更新已暂停' : '自动更新 · 每 2 秒'}{state.updated && ` · ${state.updated.toLocaleTimeString('zh-CN', { hour12: false })}`}</small>
        <button className="button subtle" onClick={() => setPaused(value => !value)}>{paused ? <Play size={14} /> : <Pause size={14} />}{paused ? '恢复自动更新' : '暂停自动更新'}</button>
        <button className="icon-button" aria-label="刷新分析进度" onClick={state.refresh} disabled={state.loading}><RefreshCw size={15} /></button></div>
      <ErrorNotice error={state.error} />
      {!done && recoveryAvailable(task) && <p className="notice warning">任务心跳已超过一分钟未更新。可请求恢复，服务端会再次核对执行权；查看进度不会自动重启任务。</p>}
      {task.last_error && <div className="notice warning"><span>{task.last_error.startsWith('BUDGET_EXHAUSTED') ? '本次分析预算已用尽。若需继续调查，请发起重新分析。' : task.last_error}</span></div>}
      {task.cancel_requested && !done && <p className="notice info">正在停止分析，等待当前任务退出。</p>}
      {allowed && ['open', 'in_progress'].includes(incident.status) && <div className="ops-task-actions">
        {recoveryAvailable(task) && <button className="button secondary" onClick={() => setControl('resume')}><Play size={15} />恢复本次分析</button>}
        {!done && !task.cancel_requested && <button className="button subtle" onClick={() => setControl('cancel')}><Square size={13} />停止分析</button>}
      </div>}
    </div>
    {report ? <ReportContent report={report} allowed={allowed} review={review} evidence={setEvidence} /> : proposal ? <RoutingContent proposal={proposal} directory={directory} /> :
      <div className="ops-result-wait"><FileSearch size={23} /><p>{done ? '本次任务没有生成可审阅的结果。' : '调查完成后，根因假设与引用日志会显示在这里。'}</p></div>}
    <StepHistory events={events} />
    <details className="ops-run-details"><summary>任务信息与资源用量</summary><dl className="ops-facts"><dt>任务 ID</dt><dd>{task.id}</dd><dt>会话 ID</dt><dd>{task.session_id}</dd>
      <dt>累计 token</dt><dd>{task.token_count.toLocaleString()} / {task.budget.max_tokens.toLocaleString()}</dd><dt>数据查询</dt><dd>{task.query_count} / {task.budget.max_queries}</dd></dl></details>
    {evidence && <EvidenceDialog client={client} evidence={evidence} events={events} close={() => setEvidence(undefined)} />}
    {control && <ConfirmAction title={control === 'resume' ? '恢复本次分析' : '停止当前分析'} danger={control === 'cancel'} action={control === 'resume' ? '确认恢复' : '确认停止'}
      description={control === 'resume' ? '继续原任务的会话与调查记录。已消耗的时间和用量会保留。' : '停止 AI 调查，已收集的日志和工单处理记录会保留。'} close={() => setControl(undefined)}
      confirm={async () => { await action.run('/ai-tasks/' + taskId + '/' + control, {}); state.refresh(); changed(); }} />}
  </>;
}

function ReportContent({ report, allowed, review, evidence }: { report: Report; allowed: boolean; review: AnalysisProps['review']; evidence: (value: Evidence) => void }) {
  const byId = new Map(report.evidence.map(line => [line.id, line]));
  return <section className="ops-report" aria-label="AI 分析报告">
    <div className="ops-report-title"><h3><BookOpen size={19} />调查结果</h3><span className={'pill ' + (report.review_status === 'pending' ? 'amber' : 'mint')}>{({ pending: '待人工审阅', accepted: '已接纳', rejected: '未接纳 · 原稿保留' })[report.review_status]}</span></div>
    {report.body.outcome === 'insufficient_evidence' && <div className="notice warning">现有日志不足以支持根因判断。以下列出信息缺口与后续调查建议。</div>}
    <p className="ops-prose">{report.body.summary}</p>
    {report.body.hypotheses.map((hypothesis, index) => <article className="ops-hypothesis" key={index}><div className="ops-hypothesis-title"><span>{index + 1}</span><h4>{hypothesis.statement}</h4></div>
      <p className="ops-prose">{hypothesis.explanation}</p><div className="ops-citations" aria-label={`假设 ${index + 1} 的日志证据`}>
        {hypothesis.evidence_ids.map((id, i) => { const line = byId.get(id); return line ? <button className="ops-evidence-link" key={id} onClick={() => evidence(line)}><Terminal size={14} />{line.body.service} · 记录 {line.body.position} / 第 {line.body.source_record_line} 行<ChevronRight size={13} /></button> : <span className="pill amber" key={id}>引用 {i + 1} 暂不可读</span>; })}</div>
      {hypothesis.alternatives.length > 0 && <details className="ops-alternatives"><summary>其他可能解释（{hypothesis.alternatives.length}）</summary><ul>{hypothesis.alternatives.map((item, i) => <li key={i}>{item}</li>)}</ul></details>}</article>)}
    <div className="ops-handling"><h4>处理建议</h4><p className="ops-prose">{report.body.handling}</p></div>
    {report.body.gaps.length > 0 && <details className="ops-gaps" open><summary>仍需核实的信息（{report.body.gaps.length}）</summary><ul>{report.body.gaps.map((gap, i) => <li key={i}>{gap}</li>)}</ul></details>}
    {report.evidence.length > 0 && <details className="ops-evidence-list"><summary><FileSearch size={16} />全部引用日志（{report.evidence.length} 行）</summary>
      {report.evidence.map(line => <button key={line.id} onClick={() => evidence(line)}><span>{line.body.service} · {line.body.level} · {line.body.position}:{line.body.source_record_line}</span><code>{line.body.text}</code></button>)}</details>}
    {report.review_status === 'pending' ? <div className="ops-review-actions"><p>{allowed ? '核对日志证据后，形成由你确认的正式结论。' : '等待当前处理人或调度员审阅。'}</p>
      {allowed && <div><button className="button primary" onClick={() => review('accepted', report)}><Check size={16} />接纳分析</button><button className="button secondary" onClick={() => review('rejected', report)}>不接纳并改写</button></div>}</div> :
      <div className="ops-review-receipt" role="status">{report.reviews.map(item => <p key={item.id}>{item.reviewer} 于 {dateTime(item.created_at)} {item.decision === 'accepted' ? '接纳了报告' : '未接纳报告'}{item.body.reason && `：${item.body.reason}`}</p>)}</div>}
  </section>;
}

function RoutingContent({ proposal, directory }: { proposal: Proposal; directory: Directory }) {
  const reasons: Record<string,string> = { applied: '已应用分派', p0_suggestion_only: 'P0 保留现有负责人，建议由负责人确认', handoff_required: '当前工单已接手，需要确认交接',
    auto_route_disabled: '自动路由未启用', evaluation_gate_disabled: '尚未开启自动路由，保留建议供人工确认', candidate_ineligible: '候选人的当前资格不满足要求，保留现有负责人', manual_pinned: '人工指定负责人，保留建议', assignment_changed: '负责人已变更，保留建议', abstain: '依据不足，维持当前分派' };
  return <div className="ops-report"><div className="ops-report-title"><h3><GitBranch size={19} />路由建议</h3><span className="pill mint">{proposal.application.applied ? '已应用' : '仅建议'}</span></div>
    {proposal.body.decision === 'recommend' ? <div className="ops-routing-candidate"><strong>{directory.teams.get(proposal.body.team_id || '') || proposal.body.team_id}</strong><ChevronRight size={16} /><strong>{directory.operators.get(proposal.body.operator_id || '') || proposal.body.operator_id}</strong></div> : <h4>没有足够依据推荐新的负责人</h4>}
    <p className="notice info">{reasons[proposal.application.reason] || proposal.application.reason}</p><p className="ops-prose">{proposal.body.explanation}</p>
    <details className="ops-history"><summary>引用依据（{proposal.body.basis_ids.length}）</summary><p className="field-hint">对应原始检索结果见下方调查过程。</p><pre>{proposal.body.basis_ids.join('\n')}</pre></details>
  </div>;
}

function StepHistory({ events }: { events: TaskEvent[] }) {
  const steps = groupSteps(events);
  return <details className="ops-steps" open><summary><ListChecks size={18} />调查过程 <span className="count">{steps.length} steps</span></summary>
    {steps.length ? <ol>{steps.map(step => {
      const calls = step.events.filter(event => event.kind === 'tool/call');
      const summaries = step.events.filter(event => event.kind === 'assistant/message' && typeof event.body.summary === 'string' && event.body.summary);
      return <li key={step.key}><details><summary><span className={'ops-step-dot ' + (step.finished ? 'finished' : '')}>{step.finished ? <Check size={13} /> : <Activity size={13} />}</span>
        <strong>Turn {step.turn} · Step {step.number}</strong><span>{calls.length ? [...new Set(calls.map(call => toolLabels[String(call.body.name)] || String(call.body.name)))].join('、') : '模型分析'}</span></summary>
        <div className="ops-step-content">{summaries.map(event => <p className="ops-prose" key={event.seq}>{String(event.body.summary)}</p>)}
          {calls.map(call => { const result = step.events.find(event => event.kind === 'tool/result' && (event.body.message as { toolCallId?: string } | undefined)?.toolCallId === call.body.callId);
            return <details className="ops-tool" key={call.seq}><summary><Terminal size={14} />{toolLabels[String(call.body.name)] || String(call.body.name)}<small>{result ? '已返回' : '等待返回'}</small></summary>
              <h4>调用参数</h4><pre>{pretty(call.body.arguments)}</pre><h4>工具结果</h4><pre>{result ? toolResult(result) : '尚未收到结果'}</pre></details>; })}</div>
      </details></li>;
    })}</ol> : <p className="ops-card-body field-hint">任务开始后将展示实际调查步骤。</p>}
  </details>;
}
function pretty(value: unknown) { try { return JSON.stringify(typeof value === 'string' ? JSON.parse(value) : value, null, 2); } catch { return String(value); } }
function toolResult(event: TaskEvent) {
  const content = (event.body.message as { content?: Array<{ text?: string }> } | undefined)?.content;
  return content ? content.map(item => item.text ? pretty(item.text) : '').join('\n') : pretty(event.body);
}


function EvidenceDialog({ client, evidence, events, close }: { client: OpsClient; evidence: Evidence; events: TaskEvent[]; close: () => void }) {
  const load = useCallback((signal: AbortSignal) => client.get<Evidence>('/evidence/' + evidence.id, signal), [client, evidence.id]);
  const state = useOpsQuery(load);
  const line = state.data || evidence;
  const context = evidenceContext(line, events);
  return <Modal title="日志证据" onClose={close}><div className="editor-body ops-evidence-dialog">
    <ErrorNotice error={state.error} /><div className="ops-inline-meta"><span className="pill blue">{line.body.service}</span><span className="pill muted">{line.body.level}</span><small>{dateTime(line.body.occurred_at)}</small></div>
    <dl className="ops-facts"><dt>来源</dt><dd>{line.body.source} / {line.body.stream}</dd><dt>实例</dt><dd>{line.body.instance}</dd>
      <dt>源记录 / 行</dt><dd>{line.body.record_id} · 位置 {line.body.position} · 第 {line.body.source_record_line} 行</dd><dt>快照行号</dt><dd>第 {line.line} 行</dd>
      <dt>Trace ID</dt><dd>{line.body.trace_id || '未记录（背景日志）'}</dd><dt>Span ID</dt><dd>{line.body.span_id || '未记录'}</dd></dl>
    <h3>引用原文</h3><pre className="ops-log-highlight">{line.body.text}</pre>
    <h3>本次分析读取的前后日志</h3>{context ? <><div className="ops-log-context">{context.lines.map(record => <div key={record.id} className={record.body.record_id === line.body.record_id ? 'selected' : ''}>
      <span>{record.body.position}:{record.body.source_record_line} {record.body.level}</span><code>{record.body.text}</code>
      <small>{record.body.trace_id || '无 Trace ID'}</small></div>)}</div>{context.truncated && <p className="notice warning">当前工具结果只包含部分上下文，完整检索范围请核对调查步骤。</p>}</> : <p className="field-hint">本次调查记录中没有这条日志的前后文；这里只展示实际引用的内容。</p>}
    <details className="ops-history"><summary><History size={15} />证据来源与校验信息</summary><dl className="ops-facts"><dt>证据 ID</dt><dd>{line.id}</dd><dt>快照 ID</dt><dd>{line.snapshot_id}</dd><dt>内容哈希</dt><dd>{line.content_hash || '正在读取…'}</dd></dl>
      {line.query && <pre>{JSON.stringify(line.query, null, 2)}</pre>}</details>
  </div><div className="editor-footer"><button className="button secondary" onClick={close}>关闭证据</button></div></Modal>;
}
