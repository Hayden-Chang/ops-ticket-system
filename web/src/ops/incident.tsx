import { ArrowLeft, Check, CheckCheck, Clock3, FilePenLine, RefreshCw, ShieldAlert, UserRound, Users } from 'lucide-react';
import { useCallback, useState, type FormEvent } from 'react';
import { dateTime, Empty, ErrorNotice, Loading, message, Modal } from '../ui';
import { OpsApiError, OpsClient } from './client';
import { assignmentLabels, canHandle, canReadAnalysis, gapLabels } from './domain';
import { useOpsMutation, useOpsQuery } from './hooks';
import { IncidentState, PriorityBadge, type Directory } from './index';
import { AnalysisPanel } from './analysis';
import type { Identity, Incident, Report } from './types';

export type ReviewMode = 'accepted' | 'rejected' | 'manual';

export function IncidentDetail({ client, user, directory, id }: { client: OpsClient; user: Identity; directory: Directory; id: string }) {
  const load = useCallback((signal: AbortSignal) => client.get<Incident>('/incidents/' + encodeURIComponent(id), signal), [client, id]);
  const state = useOpsQuery(load, 5000);
  const [generation, setGeneration] = useState(0);
  const [notice, setNotice] = useState('');
  const [editor, setEditor] = useState<{ mode: ReviewMode; report?: Report }>();
  const mutation = useOpsMutation(client);
  const refresh = useCallback(() => { state.refresh(); setGeneration(value => value + 1); }, [state.refresh]);
  const incident = state.data;
  if (!incident) return <><a className="back-link" href="#/ops"><ArrowLeft size={16} />返回工单列表</a><ErrorNotice error={state.error} />
    {state.loading ? <Loading /> : <Empty title="暂时无法打开工单" body="请确认工单仍然存在，并且当前身份有访问权限。" action={<button className="button secondary" onClick={refresh}>重新读取</button>} />}</>;
  const allowed = canHandle(user, incident);
  const active = ['open', 'in_progress'].includes(incident.status);
  const person = directory.operators.get(incident.primary_operator_id || '') || incident.primary_operator_id || '尚无负责人';
  async function acknowledge() {
    if (!incident) return;
    try {
      await mutation.run('/incidents/' + id + '/acknowledge', { expected_version: incident.assignment_version });
      setNotice('已确认接单，工单进入处理中。'); refresh();
    } catch { refresh(); }
  }
  return <>
    <a className="back-link" href="#/ops"><ArrowLeft size={16} />返回工单列表</a>
    <header className="ops-incident-heading"><div className="ops-heading-meta"><PriorityBadge priority={incident.priority} /><span className="ops-ticket-id">工单 #{id.slice(0, 8)}</span><IncidentState incident={incident} /></div>
      <h1>{incident.summary}</h1><div className="ops-heading-bottom"><p>{incident.service} <span>·</span> {incident.environment} <span>·</span> {dateTime(incident.opened_at)} 创建</p>
        <button className="button secondary" onClick={refresh} disabled={state.loading}><RefreshCw size={16} />刷新详情</button></div></header>
    <ErrorNotice error={state.error || mutation.error} />
    {state.error && <p className="field-hint">更新中断，当前显示上次成功读取的数据。</p>}
    {notice && <div className="notice success" role="status"><Check size={17} />{notice}</div>}
    {incident.priority === 'P0' && active && <div className="ops-p0-notice"><ShieldAlert size={21} /><div><strong>优先响应故障</strong><p>当前主责：{person}。请先确认处理，AI 调查结果会继续补充。</p></div></div>}
    <div className="ops-detail-grid">
      <div className="ops-detail-main">
        {canReadAnalysis(user) ? <AnalysisPanel client={client} incident={incident} directory={directory} allowed={allowed} generation={generation} changed={refresh}
          review={(mode, report) => setEditor({ mode, report })} /> : <section className="panel"><Empty title="当前为工单只读权限" body="AI 调查和日志证据需要处理人或调度员权限。" /></section>}
        <section className="panel ops-conclusion" aria-label="正式处理结论"><div className="section-bar"><h2><CheckCheck size={19} />正式处理结论</h2>
          {allowed && <button className="button secondary" onClick={() => setEditor({ mode: 'manual' })}><FilePenLine size={16} />{incident.conclusions?.length ? '补充人工结论' : '填写人工结论'}</button>}</div>
          {incident.conclusions?.length ? <div className="ops-card-body"><ConclusionText conclusion={incident.conclusions[0]} />
            {incident.conclusions.length > 1 && <details className="ops-history"><summary>查看历史结论（{incident.conclusions.length - 1}）</summary>
              {incident.conclusions.slice(1).map(conclusion => <article key={conclusion.id}><ConclusionText conclusion={conclusion} /></article>)}</details>}</div> :
            <Empty title="尚未形成正式结论" body="处理人接纳 AI 报告或填写人工结论后，会在此保留版本记录。" />}
        </section>
      </div>
      <aside className="ops-detail-aside">
        <section className="panel" aria-label="工单分派"><div className="section-bar"><h2><Users size={18} />工单分派</h2>{incident.manual_pinned && <span className="pill muted">人工固定</span>}</div>
          <div className="ops-card-body"><div className="ops-owner"><span className="ops-avatar"><UserRound size={24} /></span><div><small>当前处理人</small><strong>{person}</strong>
            <span>{directory.teams.get(incident.assigned_team_id || '') || incident.assigned_team_id || '等待分诊'}</span></div></div>
            <dl className="ops-facts"><dt>分派依据</dt><dd>{assignmentLabels[incident.assignment_source] || incident.assignment_source}</dd>
              <dt>服务归属</dt><dd>{directory.teams.get(incident.service_owner_team_id || '') || incident.service_owner_team_id || '尚未登记'}</dd>
              <dt>响应状态</dt><dd>{incident.acknowledged_at ? `${directory.operators.get(incident.acknowledged_by || '') || incident.acknowledged_by} 已确认` : '尚未确认接单'}</dd>
              <dt>升级次数</dt><dd>{incident.escalation_level} 次</dd>
              {incident.next_escalation_at && <><dt>下次升级</dt><dd><Clock3 size={13} />{dateTime(incident.next_escalation_at)}</dd></>}
            </dl>
            {incident.assignment_basis.gap && <div className="notice warning">{gapLabels[incident.assignment_basis.gap] || incident.assignment_basis.gap}。{incident.primary_operator_id ? '当前已由兜底负责人响应。' : '需要调度员安排负责人。'}</div>}
            {active && !incident.acknowledged_at && allowed && <button className="button primary" disabled={mutation.busy || !incident.primary_operator_id} onClick={() => void acknowledge()}><Check size={17} />{mutation.busy ? '正在提交…' : '确认接单'}</button>}
            <details className="ops-history"><summary>查看分级与分派记录</summary><h3>分级依据</h3><pre>{JSON.stringify(incident.priority_basis, null, 2)}</pre><h3>分派依据</h3><pre>{JSON.stringify(incident.assignment_basis, null, 2)}</pre></details>
          </div></section>
        <section className="panel" aria-label="通知状态"><div className="section-bar"><h2>通知与响应</h2></div><div className="ops-card-body">
          {incident.notifications?.length ? incident.notifications.map(notification => <div className="ops-notification" key={notification.id}>
            <div><strong>{directory.operators.get(notification.recipient_id || '') || notification.recipient_id || '控制台 / 配置提醒'}</strong>
              <span className={'pill ' + (notification.status === 'failed' ? 'amber' : 'muted')}>{({ pending: '待发送', sending: '发送中', delivered: '已送达', provider_accepted: '渠道已接收', failed: '发送失败', superseded: '已被新通知替代' } as Record<string,string>)[notification.status] || notification.status}</span></div>
            <small>{({ assigned: '工单分派', escalation: '超时升级', configuration_gap: '配置缺失' } as Record<string,string>)[notification.kind] || notification.kind} · 已尝试 {notification.attempt} 次</small>
            {notification.last_error && <p className="field-hint">{notification.last_error}</p>}</div>) : <p className="field-hint">尚无通知记录。</p>}
          <p className="field-hint">渠道接收或送达消息，不等于处理人已确认接单。</p></div></section>
      </aside>
    </div>
    {editor && <ReviewEditor client={client} incident={incident} mode={editor.mode} report={editor.report} close={() => setEditor(undefined)}
      saved={text => { setNotice(text); setEditor(undefined); refresh(); }} changed={refresh} />}
  </>;
}

function ConclusionText({ conclusion }: { conclusion: NonNullable<Incident['conclusions']>[number] }) {
  return <><div className="ops-inline-meta"><span className="pill mint">版本 {conclusion.version}</span><strong>{conclusion.origin === 'manual' ? '人工结论' : '已接纳 AI 分析'}</strong><small>{conclusion.author} · {dateTime(conclusion.created_at)}</small></div>
    <h3>根因分析</h3><p className="ops-prose">{conclusion.root_cause}</p><h3>处理方式</h3><p className="ops-prose">{conclusion.handling}</p>
    {conclusion.reason && <p className="field-hint">说明：{conclusion.reason}</p>}</>;
}

function ReviewEditor({ client, incident, mode: initialMode, report, close, saved, changed }: {
  client: OpsClient; incident: Incident; mode: ReviewMode; report?: Report; close: () => void; saved: (notice: string) => void; changed: () => void;
}) {
  const [mode, setMode] = useState(initialMode);
  const [version, setVersion] = useState(incident.conclusion_version);
  const [root, setRoot] = useState(''), [handling, setHandling] = useState(''), [reason, setReason] = useState('');
  const [conflict, setConflict] = useState(false), [alreadyReviewed, setAlreadyReviewed] = useState(false);
  const [reading, setReading] = useState(false), [reloadMessage, setReloadMessage] = useState('');
  const mutation = useOpsMutation(client);
  const title = mode === 'accepted' ? '接纳 AI 分析' : mode === 'rejected' ? '不接纳并改写' : '填写人工结论';
  async function submit(event: FormEvent) {
    event.preventDefault(); if (mutation.busy || reading || conflict) return;
    const payload = mode === 'manual' ? { expected_conclusion_version: version, root_cause: root.trim(), handling: handling.trim(), reason: reason.trim() } :
      { expected_conclusion_version: version, report_version: report!.version, decision: mode, reason: reason.trim(),
        ...(mode === 'rejected' && { root_cause: root.trim(), handling: handling.trim() }) };
    const path = mode === 'manual' ? '/incidents/' + incident.id + '/conclusions' : '/reports/' + report!.id + '/reviews';
    try {
      await mutation.run(path, payload);
      saved(mode === 'accepted' ? '已接纳分析并保存正式结论。' : '已保存人工根因分析与处理方式，原 AI 报告完整保留。');
    } catch (error) {
      if (error instanceof OpsApiError && error.status === 409) { setConflict(true); changed(); }
    }
  }
  async function reload() {
    setReading(true); setReloadMessage('');
    try {
      const latest = await client.get<Incident>('/incidents/' + incident.id);
      const latestReport = mode !== 'manual' && report ? await client.get<Report>('/reports/' + report.id) : undefined;
      setVersion(latest.conclusion_version);
      const reviewed = !!latestReport && latestReport.review_status !== 'pending';
      setAlreadyReviewed(reviewed); setConflict(reviewed);
      setReloadMessage(reviewed ? '该报告已审阅。你的输入仍保留，可改为补充人工结论。' : `已载入结论版本 ${latest.conclusion_version}。请核对后再次提交。`);
      mutation.clearError(); changed();
    } catch (error) { setReloadMessage(message(error)); }
    finally { setReading(false); }
  }
  return <Modal title={title} onClose={close} locked={mutation.busy || reading}><form onSubmit={submit}>
    <div className="editor-body ops-review-form">
      <p>{mode === 'accepted' ? '将报告中的根因假设和处理建议保存为正式结论。工单不会因此自动关闭。' : '填写你的调查结论和处理方式，原 AI 报告与历史结论会继续保留。'}</p>
      <small>当前结论版本 {version} → 保存为版本 {version + 1}</small>
      {mode === 'accepted' && <div className="ops-review-preview">{report?.body.summary}</div>}
      {mode !== 'accepted' && <><label>根因分析<textarea rows={5} required maxLength={12000} value={root} onChange={event => setRoot(event.target.value)} disabled={mutation.busy} placeholder="说明已确认的原因与尚待核实的信息" /></label>
        <label>处理方式<textarea rows={4} required maxLength={12000} value={handling} onChange={event => setHandling(event.target.value)} disabled={mutation.busy} placeholder="记录已采取的措施或下一步处理方案" /></label></>}
      <label>{mode === 'rejected' ? '不接纳原因' : '补充说明（可选）'}<textarea rows={2} required={mode === 'rejected'} maxLength={2000} value={reason} onChange={event => setReason(event.target.value)} disabled={mutation.busy} /></label>
      <ErrorNotice error={mutation.error} />
      {reloadMessage && <p className="notice info" role="status">{reloadMessage}</p>}
      {conflict && !alreadyReviewed && <button type="button" className="button secondary" disabled={reading} onClick={() => void reload()}>{reading ? '正在读取…' : '载入最新版本，保留输入'}</button>}
      {alreadyReviewed && <button type="button" className="button secondary" onClick={() => { setMode('manual'); setAlreadyReviewed(false); setConflict(false); }}>改为补充人工结论</button>}
    </div><div className="editor-footer"><button type="button" className="button secondary" disabled={mutation.busy || reading} onClick={close}>取消</button>
      <button className="button primary" disabled={mutation.busy || reading || conflict || (mode !== 'accepted' && (!root.trim() || !handling.trim()))}>{mutation.busy ? '正在保存…' : mode === 'accepted' ? '确认接纳' : '保存人工结论'}</button></div>
  </form></Modal>;
}
