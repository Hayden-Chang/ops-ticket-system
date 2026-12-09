import test from 'node:test';
import assert from 'node:assert/strict';
import { OpsClient, OpsApiError, WriteIntent, query } from '../src/ops/client.ts';

test('workspace reads and writes omit browser credentials while keeping write idempotency', async () => {
  const calls = [];
  const client = new OpsClient(undefined, undefined, async (path, options) => { calls.push({ path, ...options }); return Response.json({ ok: true }); });
  await client.get('/me');
  const send = client.mutation('/injections', { priority: 'P0', service: 'pay-api', environment: 'production' });
  await send();
  await send();
  for (const call of calls) assert.equal(call.headers.Authorization, undefined);
  assert.equal(calls[0].headers['Idempotency-Key'], undefined);
  assert.ok(calls[1].headers['Idempotency-Key']);
  assert.equal(calls[1].headers['Idempotency-Key'], calls[2].headers['Idempotency-Key']);
  assert.equal(calls[1].headers['Content-Type'], 'application/json');
});

test('native fetch is invoked without binding its receiver to OpsClient', async () => {
  const client = new OpsClient('token', undefined, async function () {
    // Browser fetch rejects an arbitrary object as its Window receiver.
    assert.equal(this, undefined);
    return Response.json({ ready: true });
  });
  assert.equal((await client.get('/health')).ready, true);
});

test('authenticated reads keep credentials out of URL and do not create write keys', async () => {
  const calls = [];
  const client = new OpsClient('private-ui-token', undefined, async (path, options) => {
    calls.push({ path, ...options }); return Response.json({ actor: 'alice' });
  });
  assert.deepEqual(await client.get('/me'), { actor: 'alice' });
  assert.equal(calls[0].path, '/api/ops/me');
  assert.equal(calls[0].headers.Authorization, 'Bearer private-ui-token');
  assert.equal(calls[0].headers['Idempotency-Key'], undefined);
  assert.equal(calls[0].method, 'GET');
  assert.equal(calls[0].redirect, 'error');
});

test('an uncertain write retries the exact body and idempotency key', async () => {
  const calls = [];
  const client = new OpsClient('token', undefined, async (_url, options) => {
    calls.push(options);
    if (calls.length === 1) throw new TypeError('connection reset after commit');
    return Response.json({ conclusion: { version: 1 } });
  });
  const original = { expected_conclusion_version: 0, root_cause: 'database capacity' };
  const send = client.mutation('/reports/r/reviews', original);
  original.root_cause = 'edited outside the submitted snapshot';
  await assert.rejects(send(), error => error instanceof OpsApiError && error.code === 'NETWORK_ERROR');
  assert.equal((await send()).conclusion.version, 1);
  assert.equal(calls[0].headers['Idempotency-Key'], calls[1].headers['Idempotency-Key']);
  assert.equal(JSON.parse(calls[1].body).root_cause, 'database capacity');
});

test('editing a submission or changing identity creates a new operation', async () => {
  const calls = [];
  const transport = async (_url, options) => { calls.push(options); if (calls.length < 4) throw new TypeError('uncertain delivery'); return Response.json({ saved: true }); };
  const alice = new OpsClient('alice-token', undefined, transport);
  const bob = new OpsClient('bob-token', undefined, transport);
  const intent = new WriteIntent();
  await assert.rejects(intent.execute(alice, '/reports/r/reviews', { decision: 'accepted' }));
  await assert.rejects(intent.execute(alice, '/reports/r/reviews', { decision: 'accepted' }));
  await assert.rejects(intent.execute(alice, '/reports/r/reviews', { decision: 'rejected' }));
  await intent.execute(bob, '/reports/r/reviews', { decision: 'rejected' });
  assert.equal(calls[0].headers['Idempotency-Key'], calls[1].headers['Idempotency-Key']);
  assert.notEqual(calls[1].headers['Idempotency-Key'], calls[2].headers['Idempotency-Key']);
  assert.notEqual(calls[2].headers['Idempotency-Key'], calls[3].headers['Idempotency-Key']);
  assert.equal(calls[3].headers.Authorization, 'Bearer bob-token');
});

test('a later resume after confirmed completion is a new operation', async () => {
  const keys = [];
  const client = new OpsClient('token', undefined, async (_url, options) => {
    keys.push(options.headers['Idempotency-Key']); return Response.json({ status: 'recovering' });
  });
  const intent = new WriteIntent();
  await intent.execute(client, '/ai-tasks/task/resume', {});
  // The task ran, then failed again. Resuming it is a new action with the same payload.
  await intent.execute(client, '/ai-tasks/task/resume', {});
  assert.notEqual(keys[0], keys[1]);
});

test('401 expires the session while 403 and version conflicts retain it', async () => {
  let expired = 0;
  for (const [status, code] of [[403, 'FORBIDDEN'], [409, 'VERSION_CONFLICT'], [401, 'UNAUTHENTICATED']]) {
    const client = new OpsClient('token', () => expired++, async () => Response.json({ code, detail: 'detail' }, { status }));
    await assert.rejects(client.get('/me'), error => error.status === status && error.code === code);
  }
  assert.equal(expired, 1);
});

test('gateway errors, validation errors and invalid JSON surface actionable failures', async () => {
  for (const response of [Response.json({ error: { code: 'OPS_UNAVAILABLE' } }, { status: 503 }),
    Response.json({ detail: [{ msg: 'required' }] }, { status: 422 }), new Response('<html>gateway</html>')]) {
    const client = new OpsClient('token', undefined, async () => response);
    await assert.rejects(client.get('/incidents'), error => error instanceof OpsApiError && !error.message.includes('[object Object]'));
  }
});

test('aborted reads stay aborted and filters are encoded without empty values', async () => {
  const controller = new AbortController(); controller.abort();
  const client = new OpsClient('token', undefined, async (_url, options) => { options.signal.throwIfAborted(); });
  await assert.rejects(client.get('/incidents', controller.signal), error => error.name === 'AbortError');
  assert.equal(query({ priority: 'P0', operator: 'a/b', after: '', limit: 20 }), '?priority=P0&operator=a%2Fb&limit=20');
  await assert.rejects(client.get('//another-host'), /Invalid operations API path/);
});
