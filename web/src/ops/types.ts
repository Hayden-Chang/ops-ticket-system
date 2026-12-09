export type Priority = 'P0' | 'P1' | 'P2' | 'P3';
export type TaskStatus = 'queued' | 'starting' | 'running' | 'recovering' | 'succeeded' | 'insufficient_evidence' | 'failed' | 'cancelled';
export interface Identity { tenant: string; actor: string; roles: string[] }
export interface Page<T> { items: T[]; next: string | null }
export interface CatalogEntry { id: string; body: { name: string; active: boolean; team_id?: string; description?: string }; version: number }
export interface TaskSummary {
  id: string; kind: 'rca' | 'routing'; revision: number; status: TaskStatus; result_id: string | null;
  created_at: string; heartbeat_at: string | null; last_error: string | null;
}
export interface Task extends TaskSummary {
  session_id: string; run_epoch: number; step_count: number; query_count: number; token_count: number;
  cancel_requested: boolean; budget: { max_seconds: number; max_steps: number; max_queries: number; max_tokens: number };
  progress: { stage: string; updated_at: string | null; elapsed_seconds: number; steps: number };
}
export interface Conclusion {
  id: string; version: number; origin: 'manual' | 'accepted_ai'; author: string; created_at: string;
  root_cause: string; handling: string; reason: string;
}
export interface Incident {
  id: string; priority: Priority; status: string; summary: string; service: string; environment: string; opened_at: string;
  assigned_team_id: string | null; primary_operator_id: string | null; service_owner_team_id: string | null;
  assignment_source: string; assignment_version: number; acknowledged_at: string | null; acknowledged_by: string | null;
  next_escalation_at: string | null; escalation_level: number; manual_pinned: boolean; conclusion_version: number;
  assignment_basis: { source?: string; gap?: string | null; candidate_teams?: string[]; rules?: string[] };
  priority_basis: Array<Record<string, unknown>>; alert: { trace_ids: string[]; source: string; occurred_at: string };
  tasks?: TaskSummary[]; conclusions?: Conclusion[];
  notifications?: Array<{ id: string; kind: string; recipient_id: string | null; status: string; attempt: number; last_error: string | null }>;
}
export interface Evidence {
  id: string; snapshot_id: string; line: number; content_hash?: string; query?: Record<string, unknown>;
  body: { text: string; level: string; source: string; record_id: string; service: string; environment: string;
    instance: string; stream: string; position: number; occurred_at: string; trace_id: string | null;
    span_id: string | null; source_record_line: number };
}
export interface Report {
  id: string; version: number; review_status: 'pending' | 'accepted' | 'rejected'; evidence: Evidence[];
  body: { outcome: 'supported_hypotheses' | 'insufficient_evidence'; summary: string; handling: string; gaps: string[];
    hypotheses: Array<{ statement: string; explanation: string; evidence_ids: string[]; alternatives: string[] }> };
  reviews: Array<{ id: string; reviewer: string; decision: string; created_at: string; body: { reason?: string } }>;
}
export interface Proposal {
  id: string; body: { decision: 'recommend' | 'abstain'; team_id?: string; operator_id?: string; explanation: string; basis_ids: string[] };
  application: { applied: boolean; reason: string };
}
export interface TaskEvent { seq: number; kind: string; body: Record<string, unknown>; created_at: string }
export interface Step { key: string; turn: number; number: number; events: TaskEvent[]; finished: boolean }
