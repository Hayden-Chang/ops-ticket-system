import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from ops.auth import Auth
from ops.core import identifier
from ops.proxy import workspace_request
from services.gateway import app as gateway
from services.ops_api import create_app
from test_ops_backend import OpsDatabaseCase


class WorkspaceProxyTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.enterContext(patch.dict(os.environ, {'OPS_API_TARGET': 'http://ops-api:8110', 'OPS_WEB_TOKEN': 'server-only-workspace-credential'}))
        real_client = httpx.AsyncClient
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"ok":true}'
        def upstream(request):
            self.seen.append(request)
            return httpx.Response(200, headers={'content-type': 'application/json'}, stream=Stream())
        self.enterContext(patch('ops.proxy.httpx.AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(upstream), **kw)))
        self.client = self.enterContext(TestClient(gateway))

    def test_only_workspace_operations_receive_server_identity(self):
        allowed = {
            'GET': ['me', 'incidents', 'incidents/incident-1', 'incidents/incident-1/events',
                    'injections', 'injection-options', 'injections/exercise-1', 'catalog/teams', 'catalog/operators',
                    'ai-tasks/task-1', 'ai-tasks/task-1/events', 'ai-tasks/task-1/stream',
                    'reports/report-1', 'proposals/proposal-1', 'evidence/evidence-1'],
            'POST': ['injections', 'incidents/incident-1/acknowledge', 'incidents/incident-1/ai-tasks',
                     'incidents/incident-1/conclusions', 'ai-tasks/task-1/resume', 'ai-tasks/task-1/cancel', 'reports/report-1/reviews'],
        }
        for method, paths in allowed.items():
            for path in paths:
                with self.subTest(method=method, path=path):
                    response = self.client.request(method, '/api/ops/'+path, headers={'Idempotency-Key': 'request-1'})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(self.seen[-1].headers['authorization'], 'Bearer server-only-workspace-credential')
                    self.assertEqual(self.seen[-1].headers['idempotency-key'], 'request-1')
                    self.assertNotIn('credential', response.text)

    def test_non_workspace_routes_do_not_inherit_credentials(self):
        for method, path in [('PUT', 'catalog/teams/team-1'), ('GET', 'settings'), ('GET', 'metrics'),
                             ('POST', 'alerts'), ('POST', 'observability/logs'), ('POST', 'policies/preview'),
                             ('POST', 'incidents/id/priority'), ('POST', 'internal/tasks/claim'), ('DELETE', 'incidents/id')]:
            with self.subTest(method=method, path=path):
                self.client.request(method, '/api/ops/'+path)
                self.assertNotIn('authorization', self.seen[-1].headers)
        for path in ['incidents/../settings', 'incidents/id/extra', 'reports/%2e%2e/reviews', '/me']:
            self.assertFalse(workspace_request('GET', path))
            self.assertFalse(workspace_request('POST', path))

    def test_explicit_credentials_are_never_replaced(self):
        for value in ['Bearer user-supplied-token', 'Bearer invalid', '']:
            self.client.get('/api/ops/me', headers={'Authorization': value})
            self.assertEqual(self.seen[-1].headers['authorization'], value)

    def test_missing_server_configuration_fails_without_upstream_or_secret(self):
        with patch.dict(os.environ, {'OPS_WEB_TOKEN': ''}):
            response = self.client.get('/api/ops/me')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['error']['code'], 'OPS_WEB_UNAVAILABLE')
        self.assertEqual(self.seen, [])

    def test_foreign_browser_origin_cannot_use_workspace_identity(self):
        for headers in [{'Origin': 'https://outside.example'}, {'Origin': 'null'}, {'Sec-Fetch-Site': 'cross-site'}]:
            self.assertEqual(self.client.post('/api/ops/injections', json={}, headers=headers).status_code, 403)
        self.assertEqual(self.seen, [])
        self.assertEqual(self.client.post('/api/ops/injections', json={}, headers={'Origin': 'http://testserver', 'Sec-Fetch-Site': 'same-origin'}).status_code, 200)


class WorkspaceApiTests(OpsDatabaseCase):
    def setUp(self):
        super().setUp()
        self.token = 'server-only-workspace-dispatcher'
        api = create_app(self.s, Auth({self.token: {'tenant': 't', 'actor': 'workspace', 'roles': ['dispatcher']},
                                      'other-tenant-workspace-token': {'tenant': 'other', 'actor': 'other', 'roles': ['dispatcher']}},
                                     'workspace-test-worker-token'), migrate=False)
        self.api = self.enterContext(TestClient(api))
        real_client = httpx.AsyncClient
        self.enterContext(patch.dict(os.environ, {'OPS_API_TARGET': 'http://ops-api:8110', 'OPS_WEB_TOKEN': self.token}))
        self.enterContext(patch('ops.proxy.httpx.AsyncClient', lambda **kw: real_client(transport=httpx.ASGITransport(app=api), **kw)))
        self.web = self.enterContext(TestClient(gateway))

    def test_direct_workspace_injection_assigns_once_and_exposes_complete_logs(self):
        self.assertEqual(self.web.get('/api/ops/me').json(), {'tenant': 't', 'actor': 'workspace', 'roles': ['dispatcher']})
        self.assertEqual(self.web.get('/api/ops/incidents').json()['items'], [])
        headers = {'Idempotency-Key': identifier(), 'Origin': 'http://testserver'}
        body = {'priority': 'P0', 'service': 'pay-api', 'environment': 'production'}
        first = self.web.post('/api/ops/injections', json=body, headers=headers)
        again = self.web.post('/api/ops/injections', json=body, headers=headers)
        self.assertEqual(first.status_code, 200, first.text)
        result = first.json()
        self.assertEqual(result['id'], again.json()['id'])
        self.assertEqual(result['injection']['actor'], 'workspace')
        self.assertEqual(result['incident']['primary_operator_id'], 'alice')
        self.assertEqual([(t['kind'], t['status']) for t in result['tasks']], [('rca', 'queued')])
        self.assertEqual(len(self.web.get('/api/ops/injections/'+result['id']).json()['logs']), 13)
        self.assertEqual(len(self.web.get('/api/ops/incidents').json()['items']), 1)
        self.assertEqual(self.web.get('/api/ops/ai-tasks/'+result['tasks'][0]['id']).json()['status'], 'queued')
        self.assertNotIn(self.token, first.text)

    def test_gateway_identity_stays_tenant_scoped_and_internal_apis_stay_authenticated(self):
        incident = self.incident()
        self.assertEqual(self.web.get('/api/ops/incidents/'+incident['id']).status_code, 200)
        self.assertEqual(self.web.get('/api/ops/incidents/'+incident['id'], headers={'Authorization': 'Bearer other-tenant-workspace-token'}).status_code, 404)
        self.assertEqual(self.web.get('/api/ops/me', headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        self.assertEqual(self.web.get('/api/ops/settings').status_code, 401)
        self.assertEqual(self.web.put('/api/ops/catalog/teams/new', json={}).status_code, 401)
        self.assertEqual(self.api.get('/api/ops/incidents').status_code, 401)
        self.assertEqual(self.api.post('/internal/ops/tasks/claim', json={'worker_id': 'x'}).status_code, 401)
