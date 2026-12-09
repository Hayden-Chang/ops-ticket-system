import { ArrowRight, Check, Database, FileCode2, FileSearch, FlaskConical, GitBranch, Plus, RefreshCw, ShieldCheck } from 'lucide-react';
import { useCallback, useRef, useState } from 'react';
import { dateTime, Empty, ErrorNotice, Loading, Modal, PageHeading } from '../ui';
import { OpsClient } from './client';
import { assignmentLabels, dispatcher, taskLabels } from './domain';
import { useOpsMutation, useOpsQuery } from './hooks';
import { PriorityBadge, type Directory } from './index';
import type { Identity, Incident, Priority, TaskSummary } from './types';

interface InjectionOptions {
  scenarios: Array<{ priority: Priority; title: string; description: string }>;
  services: Array<{ id: string; name: string }>;
  environments: string[];
}
interface Injection {
  id: string; incident: Incident; tasks: TaskSummary[];
  injection: { title: string; priority: Priority; actor: string; trace_id: string; counts: { logs: number; spans: number; changes: number } };
}
interface InjectionData {
  logs: Array<{ source: string; record_id: string; service: string; instance: string; position: number; level: string; text: string; trace_id: string | null; occurred_at: string }>;
  spans: Array<{ service: string; span_id: string; parent_span_id: string | null; name: string; trace_id: string }>;
  changes: Array<{ service: string; description: string; occurred_at: string }>;
}

export function InjectionPage(props: { client: OpsClient; user: Identity; directory: Directory }) {
  return <>
    <PageHeading title="工单注入" description="选择故障级别，一次写入告警和完整日志，观察真实派单与 AI 调查。" />
    {dispatcher(props.user) ? <InjectionWorkspace {...props} /> : <section className="panel"><Empty title="注入需要管理员或调度员权限" body="请检查服务端的工作台角色配置。当前工作台仍可查看已获授权的工单。" /></section>}
  </>;
}

function InjectionWorkspace({ client, directory }: { client: OpsClient; directory: Directory }) {
  const loadOptions = useCallback((signal: AbortSignal) => client.get<InjectionOptions>('/injection-options', signal), [client]);
  const loadHistory = useCallback((signal: AbortSignal) => client.get<{ items: Injection[] }>('/injections', signal), [client]);
  const options = useOpsQuery(loadOptions);
  const history = useOpsQuery(loadHistory, 3000);
  const mutation = useOpsMutation(client);
  const sending = useRef(false);
  const [selectedService, setService] = useState(''), [selectedEnvironment, setEnvironment] = useState('');
  const [activePriority, setActivePriority] = useState<Priority>();
  const [last, setLast] = useState<Injection>();
  const [showData, setShowData] = useState<Injection>();
  const service = selectedService || options.data?.services[0]?.id || '';
  const environment = selectedEnvironment || options.data?.environments[0] || '';
  const items = history.data?.items || [];
  const rows = last && !items.some(item => item.id === last.id) ? [last, ...items].slice(0, 20) : items;

  async function inject(priority: Priority) {
    if (sending.current || !service || !environment) return;
    sending.current = true; setActivePriority(priority);
    try {
      const result = await mutation.run<Injection>('/injections', { priority, service, environment });
      if (result) setLast(result);
      history.refresh();
    } catch { history.refresh(); }
    finally { sending.current = false; setActivePriority(undefined); }
  }

  return <>
    <section className="panel ops-injection-setup" aria-label="注入配置">
      <div className="ops-injection-intro"><span className="ops-app-icon"><FlaskConical size={25} /></span><div><h2>四种故障，一条完整处理链路</h2><p>演练数据写入当前租户。分派、通知和分析沿用所选服务的现有配置。</p></div></div>
      <ErrorNotice error={options.error} />
      {!options.data ? options.loading ? <Loading /> : <button className="button secondary" onClick={options.refresh}>重新读取配置</button> : <>
        <div className="ops-injection-fields"><label>目标服务<select value={service} onChange={event => setService(event.target.value)} disabled={mutation.busy || !options.data.services.length}>
          {!options.data.services.length && <option value="">尚无可用服务</option>}{options.data.services.map(item => <option key={item.id} value={item.id}>{item.name} · {item.id}</option>)}</select></label>
          <label>环境<select value={environment} onChange={event => setEnvironment(event.target.value)} disabled={mutation.busy}>{options.data.environments.map(item => <option key={item}>{item}</option>)}</select></label>
          <button className="button subtle" onClick={options.refresh} disabled={mutation.busy || options.loading}><RefreshCw size={15} />更新配置</button></div>
        {!options.data.services.length && <p className="notice warning">请先登记一个可用服务，再注入演练工单。</p>}
      </>}
      <div className="ops-injection-includes"><span><FileCode2 size={16} />13 条日志记录 · 含完整错误堆栈与前后文</span><span><GitBranch size={16} />3 个服务 span · 同一 Trace ID</span><span><Database size={16} />1 条相关变更记录</span></div>
    </section>
    <ErrorNotice error={mutation.error} />
    {mutation.error && <p className="field-hint">若提交结果尚未确认，点击同一级别按钮可安全重试；下方记录会同步显示已创建的工单。</p>}
    {options.data && <section className="ops-injection-cards" aria-label="故障场景">{options.data.scenarios.map(scenario => <article className={'panel ops-injection-card ' + scenario.priority.toLowerCase()} key={scenario.priority}>
      <PriorityBadge priority={scenario.priority} /><h2>{scenario.title}</h2><p>{scenario.description}</p>
      <button className="button primary" disabled={mutation.busy || !service || !environment} onClick={() => void inject(scenario.priority)}>
        <Plus size={17} />{activePriority === scenario.priority ? '正在注入…' : `注入 ${scenario.priority} 工单`}</button>
    </article>)}</section>}
    {last && <div className="notice success" role="status"><Check size={18} /><span>已注入 {last.injection.priority} 工单及完整日志，分析任务已登记。</span><a className="text-link" href={'#/ops/' + last.incident.id}>查看本次工单<ArrowRight size={14} /></a></div>}
    <section className="panel" aria-label="最近注入"><div className="section-bar"><h2><ShieldCheck size={19} />最近注入 <span className="count">最近 20 次</span></h2><button className="button subtle" onClick={history.refresh} disabled={history.loading}><RefreshCw size={15} />刷新注入记录</button></div>
      <div className="ops-card-body"><ErrorNotice error={history.error} />{history.error && history.data && <p className="field-hint">当前显示上次成功读取的数据。</p>}
        {!history.data && history.loading ? <Loading /> : !rows.length ? <Empty title="尚无注入记录" body="点击上方任意级别，开始一次完整的派单与分析演练。" /> : <div className="ops-injection-history">{rows.map(item => <article key={item.id} data-injection-id={item.id}>
          <div className="ops-injection-row-title"><PriorityBadge priority={item.incident.priority} /><a href={'#/ops/' + item.incident.id}>{item.incident.summary}</a><small>{dateTime(item.incident.opened_at)}</small></div>
          {item.incident.priority !== item.injection.priority && <p className="notice info">请求级别为 {item.injection.priority}，现有分级规则将工单提升为 {item.incident.priority}。</p>}
          <div className="ops-injection-row-state"><span>分派：<strong>{directory.operators.get(item.incident.primary_operator_id || '') || item.incident.primary_operator_id || '等待负责人'}</strong> · {assignmentLabels[item.incident.assignment_source] || item.incident.assignment_source}</span>
            {item.tasks.map(task => <span className="pill muted" key={task.id}>{task.kind === 'rca' ? '根因分析' : '路由分析'} · {taskLabels[task.status]}</span>)}</div>
          <div className="ops-injection-row-footer"><small>{item.incident.service} · {item.incident.environment} · {item.injection.counts.logs} 条日志 / {item.injection.counts.spans} 个 span / {item.injection.counts.changes} 条变更</small>
            <button className="button subtle" onClick={() => setShowData(item)}><FileSearch size={15} />查看注入日志</button><a className="button secondary" href={'#/ops/' + item.incident.id}>查看工单与分析<ArrowRight size={15} /></a></div>
        </article>)}</div>}
      </div></section>
    {showData && <InjectedData client={client} item={showData} close={() => setShowData(undefined)} />}
  </>;
}

function InjectedData({ client, item, close }: { client: OpsClient; item: Injection; close: () => void }) {
  const load = useCallback((signal: AbortSignal) => client.get<InjectionData>('/injections/' + item.id, signal), [client, item.id]);
  const state = useOpsQuery(load);
  return <Modal title="本次注入的日志与链路" onClose={close}><div className="editor-body ops-injected-data">
    <p>以下为已保存的合成故障数据。AI 会据此调查，具体根因结论和引用见工单详情。</p><code className="ops-injection-trace">Trace ID：{item.injection.trace_id}</code><ErrorNotice error={state.error} />
    {!state.data ? state.loading ? <Loading /> : <button className="button secondary" onClick={state.refresh}>重新读取日志</button> : <>
      <h3>跨服务链路（{state.data.spans.length} 个 span）</h3><ul>{state.data.spans.map(span => <li key={span.span_id}><strong>{span.service}</strong> · {span.name}<small className="table-note">{span.parent_span_id || '请求入口'} → {span.span_id}</small></li>)}</ul>
      <h3>相关变更</h3>{state.data.changes.map((change, i) => <p className="notice info" key={i}>{change.service}：{change.description}</p>)}
      <h3>完整日志（{state.data.logs.length} 条记录）</h3><div className="ops-injected-logs">{state.data.logs.map(log => <article key={log.record_id} className={log.level === 'ERROR' ? 'is-error' : ''}>
        <div><strong>{log.service} · {log.level}</strong><span>记录 {log.position}</span></div><pre>{log.text}</pre><small>{log.trace_id || '背景日志 · 无 Trace ID'}</small></article>)}</div>
    </>}
  </div><div className="editor-footer"><button className="button secondary" onClick={close}>关闭日志</button></div></Modal>;
}
