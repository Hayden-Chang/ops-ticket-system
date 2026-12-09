import { ArrowRight, RefreshCw, ShieldCheck, Ticket } from 'lucide-react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { CursorNavigation, dateTime, Empty, ErrorNotice, Loading, PageHeading } from '../ui';
import { OpsClient, query } from './client';
import { assignmentLabels, incidentLabels } from './domain';
import { useOpsQuery } from './hooks';
import type { CatalogEntry, Identity, Incident, Page, Priority } from './types';
import { IncidentDetail } from './incident';
import { InjectionPage } from './injection';
import './ops.css';

export interface Directory { teams: Map<string, string>; operators: Map<string, string> }
export const blankDirectory: Directory = { teams: new Map(), operators: new Map() };

export function OpsWorkspace({ id }: { id?: string }) {
  const client = useMemo(() => new OpsClient(), []);
  const loadIdentity = useCallback((signal: AbortSignal) => client.get<Identity>('/me', signal), [client]);
  const identity = useOpsQuery(loadIdentity);
  useEffect(() => {
    try { sessionStorage.removeItem('assignment.ops.session-token'); } catch { /* No browser storage is needed. */ }
  }, []);
  const user = identity.data;
  return <div className="ops-workspace">
    {!user ? <><PageHeading title="运维工单" description="查看告警分派、AI 调查与处理结论。" />
      <section className="panel"><ErrorNotice error={identity.error} />{identity.loading ? <Loading /> :
        <Empty title="工作台暂时不可用" body="请确认工单服务已启动，然后重新加载。" action={<button className="button secondary" onClick={identity.refresh}><RefreshCw size={16} />重新加载工作台</button>} />}</section>
    </> : <>
      <div className="ops-session"><span><ShieldCheck size={15} />工作台身份：{user.actor}<span className="ops-divider">/</span>{user.tenant}
        <small>{user.roles.map(role => ({ admin: '管理员', dispatcher: '调度员', responder: '处理人', viewer: '只读' })[role] || role).join(' · ')}</small></span></div>
      <ConnectedWorkspace key={user.tenant + ':' + user.actor} client={client} user={user} id={id} />
    </>}
  </div>;
}

function ConnectedWorkspace({ client, user, id }: { client: OpsClient; user: Identity; id?: string }) {
  const loadDirectory = useCallback(async (signal: AbortSignal) => {
    async function names(kind: string) {
      const names = new Map<string, string>();
      let after: string | null = '';
      do {
        const page: Page<CatalogEntry> = await client.get('/catalog/' + kind + query({ after: after || '', limit: 200 }), signal);
        page.items.forEach(entry => names.set(entry.id, entry.body.name));
        if (page.next === after) throw new Error('组织目录分页异常，请重试。');
        after = page.next;
      } while (after);
      return names;
    }
    const [teams, operators] = await Promise.all([names('teams'), names('operators')]);
    return { teams, operators };
  }, [client]);
  const directory = useOpsQuery(loadDirectory, 60000);
  const dir = directory.data || blankDirectory;
  if (!user.roles.some(role => ['admin', 'dispatcher', 'responder', 'viewer'].includes(role))) return <Empty title="当前身份无法查看工单" body="请检查服务端的工作台角色配置。" />;
  return <>
    {directory.error && <div className="notice warning" role="status">组织名称暂时无法更新，将显示记录中的标识。<button className="text-link" onClick={directory.refresh}>重试</button></div>}
    {id === 'inject' ? <InjectionPage client={client} user={user} directory={dir} /> : id ? <IncidentDetail key={id} id={id} client={client} user={user} directory={dir} /> : <IncidentList client={client} directory={dir} />}
  </>;
}

export function PriorityBadge({ priority }: { priority: Priority }) { return <span className={'ops-priority ' + priority.toLowerCase()}><i className="dot" />{priority}</span>; }
export function IncidentState({ incident }: { incident: Incident }) {
  const label = incident.status === 'open' && !incident.primary_operator_id ? '待分派' : incidentLabels[incident.status] || incident.status;
  return <span className={'pill ' + (incident.status === 'in_progress' ? 'blue' : incident.status === 'open' ? 'amber' : 'muted')}>{label}</span>;
}

function IncidentList({ client, directory }: { client: OpsClient; directory: Directory }) {
  const [priority, setPriority] = useState(''), [status, setStatus] = useState(''), [operator, setOperator] = useState('');
  const filters = useMemo(() => ({ priority, status, operator }), [priority, status, operator]);
  return <>
    <PageHeading title="运维工单" description="关注需要响应的故障，核对分派与处理进展。" />
    <section className="panel ops-list-panel">
      <div className="ops-filters"><label>优先级<select value={priority} onChange={event => setPriority(event.target.value)}><option value="">全部优先级</option>{['P0','P1','P2','P3'].map(p => <option key={p}>{p}</option>)}</select></label>
        <label>工单状态<select value={status} onChange={event => setStatus(event.target.value)}><option value="">全部状态</option>{Object.entries(incidentLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        <label>当前处理人<select value={operator} onChange={event => setOperator(event.target.value)}><option value="">全部处理人</option>{[...directory.operators].map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        {(priority || status || operator) && <button className="button subtle" onClick={() => { setPriority(''); setStatus(''); setOperator(''); }}>清除筛选</button>}
      </div>
      <IncidentRows key={JSON.stringify(filters)} client={client} directory={directory} filters={filters} />
    </section>
  </>;
}

function IncidentRows({ client, directory, filters }: { client: OpsClient; directory: Directory; filters: Record<string, string> }) {
  const [cursors, setCursors] = useState<string[]>([]);
  const after = cursors.at(-1) || '';
  return <IncidentPage key={after} client={client} directory={directory} filters={filters} after={after} page={cursors.length + 1}
    previous={() => setCursors(value => value.slice(0, -1))} next={value => setCursors(items => [...items, value])} />;
}
function IncidentPage({ client, directory, filters, after, page, previous, next }: {
  client: OpsClient; directory: Directory; filters: Record<string, string>; after: string; page: number; previous: () => void; next: (value: string) => void;
}) {
  const load = useCallback((signal: AbortSignal) => client.get<Page<Incident>>('/incidents' + query({ ...filters, after, limit: 20 }), signal), [client, filters, after]);
  const list = useOpsQuery(load, 10000);
  const items = list.data?.items || [];
  return <>
    <div className="section-bar"><h2><Ticket size={18} />工单列表 <span className="count">本页 {items.length}</span></h2>
      <button className="button subtle" onClick={list.refresh} disabled={list.loading}><RefreshCw size={16} />刷新列表</button></div>
    {list.error && <div className="queue-messages"><ErrorNotice error={list.error} />{list.data && <small>当前显示上次成功读取的数据。</small>}</div>}
    {!list.data && list.loading ? <Loading /> : !list.data && list.error ? null : !items.length ? <Empty title="当前没有匹配的工单" body="告警接入后，工单和初始负责人会在这里显示。" /> :
      <div className="table-scroll"><table className="ops-table"><thead><tr><th>级别</th><th>工单 / 服务</th><th>状态</th><th>当前分派</th><th>创建时间</th><th><span className="ops-sr-only">查看详情</span></th></tr></thead><tbody>
        {items.map(incident => <tr key={incident.id}><td><PriorityBadge priority={incident.priority} /></td>
          <td><a className="ops-incident-link" href={'#/ops/' + incident.id}>{incident.summary}</a><small className="table-note">{incident.service} · {incident.environment} <span className="ops-ticket-id">#{incident.id.slice(0, 8)}</span></small></td>
          <td><IncidentState incident={incident} /></td><td><strong>{directory.operators.get(incident.primary_operator_id || '') || incident.primary_operator_id || '尚无负责人'}</strong>
            <small className="table-note">{directory.teams.get(incident.assigned_team_id || '') || incident.assigned_team_id || '待分诊'} · {assignmentLabels[incident.assignment_source] || incident.assignment_source}</small></td>
          <td>{dateTime(incident.opened_at)}</td><td><a href={'#/ops/' + incident.id} className="icon-button" aria-label={'查看工单：' + incident.summary}><ArrowRight size={17} /></a></td></tr>)}
      </tbody></table></div>}
    <CursorNavigation label="工单分页" page={page} after={list.data?.next} loading={list.loading} previous={previous} next={next} />
  </>;
}
