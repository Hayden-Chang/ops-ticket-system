import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveOpsRoute } from '../src/ops/routes.ts';

test('empty and unknown routes open the incident list', () => {
  for (const hash of ['', '#', '#/', '#/unknown', '#/unknown/id']) {
    assert.deepEqual(resolveOpsRoute(hash), { section: 'incidents', title: '工单列表', hash: '#/ops' });
  }
});

test('retired logistics links cannot pass their IDs or filters into the incident workspace', () => {
  for (const route of ['shipments', 'flows', 'rules', 'inbox', 'missing', 'conflicts']) {
    for (const suffix of ['', '/old-id', '/old-id?rematch=1&from=missing&status=archived']) {
      assert.deepEqual(resolveOpsRoute('#/' + route + suffix), resolveOpsRoute('#/ops'));
    }
  }
});

test('injection deep links retain their page and active navigation', () => {
  for (const hash of ['#/ops/inject', '#/ops/inject/', '#/ops/inject?unused=1']) {
    assert.deepEqual(resolveOpsRoute(hash), { id: 'inject', section: 'inject', title: '工单注入', hash: '#/ops/inject' });
  }
});

test('incident deep links retain the exact ID and select the incident list', () => {
  const id = '99e93070-6a5a-490c-937c-96c0ebe9874f';
  assert.deepEqual(resolveOpsRoute('#/ops/' + id), { id, section: 'incidents', title: '工单详情', hash: '#/ops/' + id });
  assert.deepEqual(resolveOpsRoute('#/ops/'), resolveOpsRoute('#/ops'));
});

test('malformed or nested hashes return to the list without fetching a partial incident ID', () => {
  for (const hash of ['#/ops/inject/extra', '#/ops/a/b', '#/ops/%2F', '#/ops//a']) {
    assert.deepEqual(resolveOpsRoute(hash), resolveOpsRoute('#/ops'));
  }
});
