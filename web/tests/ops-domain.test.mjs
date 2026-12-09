import test from 'node:test';
import assert from 'node:assert/strict';
import { canHandle, canReadAnalysis, duration, evidenceContext, groupSteps, mergeEvents, recoveryAvailable, terminal } from '../src/ops/domain.ts';

test('permissions use verified roles and current ownership, not displayed names', () => {
  const incident = { primary_operator_id: 'alice' };
  assert.equal(canHandle({ actor: 'alice', roles: ['viewer'] }, incident), false);
  assert.equal(canHandle({ actor: 'bob', roles: ['responder'] }, incident), false);
  assert.equal(canHandle({ actor: 'alice', roles: ['responder'] }, incident), true);
  assert.equal(canHandle({ actor: 'dispatcher', roles: ['dispatcher'] }, incident), true);
  assert.equal(canReadAnalysis({ roles: ['viewer'] }), false);
  assert.equal(canReadAnalysis({ roles: ['responder'] }), true);
});

test('progress re-delivery is deduplicated and cursor order is retained', () => {
  const a = { seq: 2, kind: 'step/start', body: { step: 1, turn: 1 } };
  const b = { seq: 3, kind: 'tool/call', body: { step: 1, turn: 1 } };
  assert.deepEqual(mergeEvents([b], [b, a]).map(item => item.seq), [2, 3]);
});

test('recovered turns with the same step number remain separate', () => {
  const event = (seq, kind, turn, step) => ({ seq, kind, body: { turn, step } });
  const steps = groupSteps([event(1, 'step/start', 1, 1), event(2, 'tool/call', 1, 1), event(3, 'step/end', 1, 1),
    event(4, 'step/start', 2, 1), event(5, 'tool/call', 2, 1), event(6, 'tool/call', 2, 1)]);
  assert.equal(steps.length, 2);
  assert.equal(steps[0].finished, true);
  assert.equal(steps[1].finished, false);
  assert.equal(steps[1].events.length, 2);
});

test('request headers and other protected events are not rendered as investigation content', () => {
  const steps = groupSteps([{ kind: 'step/start', body: { step: 1, turn: 1 } },
    { kind: 'request/header', body: { digest: 'protected' } }, { kind: 'assistant/message', body: { summary: 'Observed timeout', step: 1, turn: 1 } }]);
  assert.deepEqual(steps[0].events.map(item => item.kind), ['assistant/message']);
});

test('log context comes from the retrieved stream, not from adjacent unrelated logs', () => {
  const evidence = { id: 'e1', body: { source: 'collector', record_id: '100', service: 'pay-api', environment: 'prod', instance: 'pod1', stream: 'app.log' } };
  const result = (lines, extra = {}) => ({ kind: 'tool/result', body: { message: { content: [{ text: JSON.stringify({ query: { tool: 'read_log_context' }, lines, ...extra }) }] } } });
  const wrong = { ...evidence, body: { ...evidence.body, stream: 'other.log' } };
  assert.equal(evidenceContext(evidence, [result([wrong])]), undefined);
  assert.deepEqual(evidenceContext(evidence, [result([evidence], { next_line: 51 })]), { lines: [evidence], truncated: true });
  assert.equal(evidenceContext(evidence, [{ kind: 'tool/result', body: { message: { content: [{ text: 'not JSON' }] } } }]), undefined);
});

test('terminal states and elapsed labels reflect actual task state', () => {
  assert.equal(terminal('insufficient_evidence'), true);
  assert.equal(terminal('recovering'), false);
  assert.equal(duration(125.4), '2 分 5 秒');
  assert.equal(duration(-3), '0 秒');
});

test('recovery is offered for failed or stale active tasks, never queued, finished or budget-exhausted tasks', () => {
  const now = Date.parse('2026-12-10T01:00:00Z');
  const stale = { status: 'running', heartbeat_at: '2026-12-10T00:58:59Z', last_error: null };
  assert.equal(recoveryAvailable(stale, now), true);
  assert.equal(recoveryAvailable({ ...stale, heartbeat_at: '2026-12-10T00:59:45Z' }, now), false);
  assert.equal(recoveryAvailable({ ...stale, status: 'failed' }, now), true);
  assert.equal(recoveryAvailable({ ...stale, status: 'failed', last_error: 'BUDGET_EXHAUSTED: tokens' }, now), false);
  for (const status of ['queued', 'recovering', 'succeeded', 'insufficient_evidence', 'cancelled']) assert.equal(recoveryAvailable({ ...stale, status }, now), false);
  assert.equal(recoveryAvailable({ ...stale, heartbeat_at: 'invalid' }, now), false);
});
