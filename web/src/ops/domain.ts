import type { Evidence, Identity, Incident, Step, TaskEvent, TaskStatus, TaskSummary } from './types';

export const incidentLabels: Record<string, string> = { open: '待响应', in_progress: '处理中', resolved: '已恢复', closed: '已关闭', cancelled: '已取消' };
export const taskLabels: Record<TaskStatus, string> = {
  queued: '等待分析', starting: '正在启动', running: '分析中', recovering: '等待恢复', succeeded: '分析完成',
  insufficient_evidence: '证据不足', failed: '分析失败', cancelled: '已停止',
};
export const stages: Record<string, string> = { collecting_logs: '正在收集日志', retrieving_context: '正在查询相关信息', publishing: '正在提交结果', ...taskLabels };
export const toolLabels: Record<string, string> = {
  load_ops_skill: '读取分析流程', get_incident: '读取工单', get_operation_status: '核对任务状态', get_trace: '查询请求链路',
  search_logs: '检索日志', read_log_context: '读取错误前后日志', read_evidence_snapshot: '读取日志快照',
  get_recent_changes: '查询近期变更', search_incident_cases: '检索历史案例', search_responsibilities: '检索职责',
  get_oncall: '核对值班人员', get_service_ownership: '查询服务归属', submit_analysis_report: '提交分析报告', submit_routing_proposal: '提交路由建议',
};
export const assignmentLabels: Record<string, string> = {
  service_owner: '服务归属与值班', rule: '路由规则', routing_rule: '路由规则', fallback: '兜底分诊', emergency: '应急负责人',
  manual: '人工分派', ai: 'AI 路由', handoff: '人工交接', unassigned: '尚未分派', unassigned_critical: '等待应急分派',
};
export const gapLabels: Record<string, string> = { missing_team: '没有匹配到责任团队', no_oncall: '团队没有有效值班人员',
  conflicting_rules: '同优先级规则指向不同团队', ambiguous_team: '同优先级规则指向不同团队', team_conflict: '同优先级规则指向不同团队',
  no_candidate: '没有合格负责人', no_eligible_operator: '团队没有可接单的值班人员', missing_operator: '没有匹配到有效操作员' };
export function dispatcher(user: Identity) { return user.roles.some(role => role === 'admin' || role === 'dispatcher'); }
export function canReadAnalysis(user: Identity) { return dispatcher(user) || user.roles.includes('responder'); }
export function canHandle(user: Identity, incident: Incident) {
  return dispatcher(user) || (user.roles.includes('responder') && user.actor === incident.primary_operator_id);
}
export function terminal(status: TaskStatus) { return ['succeeded', 'insufficient_evidence', 'failed', 'cancelled'].includes(status); }
export function recoveryAvailable(task: Pick<TaskSummary, 'status' | 'heartbeat_at' | 'last_error'>, now = Date.now()) {
  if (task.last_error?.startsWith('BUDGET_EXHAUSTED')) return false;
  return task.status === 'failed' || (['starting', 'running'].includes(task.status) && !!task.heartbeat_at && now - Date.parse(task.heartbeat_at) > 60000);
}
export function duration(seconds: number) {
  const safe = Math.max(0, Math.floor(seconds));
  return safe < 60 ? `${safe} 秒` : `${Math.floor(safe / 60)} 分 ${safe % 60} 秒`;
}
export function mergeEvents(previous: TaskEvent[], incoming: TaskEvent[]) {
  const bySeq = new Map(previous.map(event => [event.seq, event]));
  incoming.forEach(event => bySeq.set(event.seq, event));
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}
export function groupSteps(events: TaskEvent[]): Step[] {
  const groups = new Map<string, Step>();
  let active: Step | undefined;
  for (const event of events) {
    if (typeof event.body.step === 'number') {
      const turn = typeof event.body.turn === 'number' ? event.body.turn : active?.turn ?? 1;
      const key = `${turn}:${event.body.step}`;
      if (!groups.has(key)) groups.set(key, { key, turn, number: event.body.step, events: [], finished: false });
      active = groups.get(key)!;
    }
    if (!active) continue;
    if (event.kind === 'step/end') active.finished = true;
    if (['assistant/message', 'tool/call', 'tool/result'].includes(event.kind)) active.events.push(event);
  }
  return [...groups.values()];
}

export function evidenceContext(evidence: Evidence, events: TaskEvent[]): { lines: Evidence[]; truncated: boolean } | undefined {
  for (const event of [...events].reverse()) {
    if (event.kind !== 'tool/result') continue;
    const message = event.body.message as { content?: Array<{ text?: string }> } | undefined;
    for (const part of message?.content || []) {
      if (!part.text) continue;
      try {
        const result = JSON.parse(part.text);
        if (result.query?.tool !== 'read_log_context' || !Array.isArray(result.lines)) continue;
        if (result.lines.some((line: Evidence) => ['source', 'record_id', 'service', 'environment', 'instance', 'stream'].every(key =>
          line.body?.[key as keyof Evidence['body']] === evidence.body[key as keyof Evidence['body']]))) {
          return { lines: result.lines, truncated: !!result.truncated || result.next_line != null };
        }
      } catch { /* Some tools return text rather than a log snapshot. */ }
    }
  }
}

