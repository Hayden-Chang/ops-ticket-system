from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch
import unittest

from fastapi.testclient import TestClient

from ops.auth import Auth
from ops.core import identifier
from ops.injections import SCENARIOS, make_bundle
from ops.models import LogRecord, Span, Change
from services.ops_api import create_app
from test_ops_backend import OpsDatabaseCase


class ScenarioTests(unittest.TestCase):
    def test_four_scenarios_have_complete_correlated_and_background_data(self):
        now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        for priority in SCENARIOS:
            with self.subTest(priority=priority):
                bundle = make_bundle({"priority": priority, "service": "pay-api", "environment": "production"}, identifier(), now, "admin")
                logs = [LogRecord.model_validate(row) for row in bundle["logs"]]
                spans = [Span.model_validate(row) for row in bundle["spans"]]
                [Change.model_validate(row) for row in bundle["changes"]]
                self.assertEqual(len(logs), 13)
                self.assertEqual(len({span.trace_id for span in spans}), 1)
                self.assertEqual({span.span_id: span.parent_span_id for span in spans}, {"edge": None, "handler": "edge", "dependency": "handler"})
                self.assertTrue(all(log.occurred_at <= now for log in logs))
                main = [log for log in logs if log.service == "pay-api"]
                error = next(log for log in main if log.level == "ERROR")
                self.assertIn('\n  at ', error.text)
                self.assertTrue(any(log.position < error.position and log.level == "INFO" for log in main))
                self.assertTrue(any(log.position > error.position and log.trace_id != error.trace_id for log in main))
                self.assertTrue(bundle["alert"]["attributes"]["synthetic"])


class InjectionTests(OpsDatabaseCase):
    def inject(self, priority="P0", key=None):
        return self.s.inject_incident("t", {"priority": priority, "service": "pay-api", "environment": "production"}, "admin", key or identifier())

    def test_four_priorities_assign_without_ai_and_all_logs_precede_task_visibility(self):
        original = self.s.create_task_in
        def check_publication(conn, incident, kind, revision):
            injection_id = incident['alert']['source_event_id']
            instances = [f'inject-{injection_id}-{component}' for component in ('edge','handler','dependency')]
            self.assertEqual(conn.execute('SELECT count(*) AS n FROM log_records WHERE instance=ANY(%s)', (instances,)).fetchone()['n'], 13)
            with self.db.transaction() as observer:
                self.assertEqual(observer.execute('SELECT count(*) AS n FROM incidents WHERE id=%s', (incident['id'],)).fetchone()['n'], 0)
                self.assertEqual(observer.execute('SELECT count(*) AS n FROM log_records WHERE instance=ANY(%s)', (instances,)).fetchone()['n'], 0)
            return original(conn, incident, kind, revision)
        for priority in SCENARIOS:
            with patch.object(self.s, 'create_task_in', side_effect=check_publication):
                result = self.inject(priority)
            self.assertEqual(result["incident"]["priority"], priority)
            self.assertEqual(result["incident"]["primary_operator_id"], "alice")
            self.assertEqual([(task["kind"], task["status"]) for task in result["tasks"]], [("rca", "queued")])
            data = self.s.injection_data("t", result["id"])
            self.assertEqual((len(data["logs"]), len(data["spans"]), len(data["changes"])), (13, 3, 1))
            task = self.s.get_task("t", result["tasks"][0]["id"])
            self.assertTrue(all(row['occurred_at'] <= datetime.fromisoformat(task['input']['data_cutoff']) for row in data['logs']))
        self.assertEqual(len(self.s.list_injections("t")["items"]), 4)

    def test_retries_and_parallel_click_redelivery_create_one_bundle(self):
        key = identifier()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.inject("P1", key), range(4)))
        self.assertEqual(len({row["id"] for row in results}), 1)
        with self.db.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM log_records").fetchone()["n"], 13)
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM ai_tasks").fetchone()["n"], 1)
        self.assert_code("IDEMPOTENCY_CONFLICT", self.inject, "P2", key)

    def test_new_clicks_do_not_correlate_or_mix_log_streams(self):
        a = self.inject("P2")
        task = self.claim()
        b = self.inject("P2")
        self.assertNotEqual(a["incident"]["id"], b["incident"]["id"])
        self.assertNotEqual(a["injection"]["trace_id"], b["injection"]["trace_id"])
        errors = self.tool(task, "search_logs", level="ERROR", trace_id=a["injection"]["trace_id"])
        evidence = errors["lines"][0]
        context = self.tool(task, "read_log_context", evidence_id=evidence["id"], before=10, after=10)
        self.assertTrue(any(line["body"]["trace_id"] is None for line in context["lines"]))
        self.assertFalse(any(b["id"] in line["body"]["record_id"] for line in context["lines"]))

    def test_unfiltered_injection_search_cannot_cite_neighboring_scenarios(self):
        first = self.inject("P0")
        task = self.claim()
        self.inject("P1")
        self.inject("P0")
        # The model may omit trace_id to collect background context; the host still scopes the exercise.
        logs = self.tool(task, "search_logs", level="ERROR")
        self.assertTrue(logs['lines'])
        self.assertTrue(all(line['body']['record_id'].startswith(first['id']+':') for line in logs['lines']), 'neighboring injection leaked into the evidence search')
        trace = self.tool(task, "get_trace", trace_id=first['injection']['trace_id'])
        self.assertTrue(trace['spans'])
        changes = self.tool(task, "get_recent_changes", service='exercise-database')
        self.assertEqual(len(changes['items']), 1)
        self.assertEqual(changes['items'][0]['id'], 'inject-'+first['id'])

    def test_failure_rolls_back_logs_incident_notifications_and_task(self):
        with patch.object(self.s, "create_task_in", side_effect=RuntimeError("injected database failure")):
            with self.assertRaisesRegex(RuntimeError, "injected database failure"):
                self.inject()
        with self.db.transaction() as conn:
            for table in ("log_records", "trace_spans", "changes", "incidents", "alerts", "notification_jobs", "ai_tasks"):
                self.assertEqual(conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"], 0, table)

    def test_missing_ownership_uses_real_fallback_and_schedules_routing(self):
        self.save("services", "pay-api", {"owner_team_id": None})
        result = self.inject()
        self.assertEqual(result["incident"]["primary_operator_id"], "triager")
        self.assertEqual({task["kind"] for task in result["tasks"]}, {"rca", "routing"})
        self.assert_code("INVALID_REFERENCE", self.s.inject_incident, "t", {"priority": "P0", "service": "missing", "environment": "production"}, "admin", identifier())

    def test_http_permissions_tenant_scope_and_read_only_refresh(self):
        auth = Auth({"admin-injection-test-token": {"tenant": "t", "actor": "admin", "roles": ["admin"]},
                     "viewer-injection-test-token": {"tenant": "t", "actor": "observer", "roles": ["viewer"]},
                     "other-injection-test-token": {"tenant": "other", "actor": "admin", "roles": ["admin"]}}, "worker-injection-test-token")
        with TestClient(create_app(self.s, auth, migrate=False)) as client:
            headers = {"Authorization": "Bearer admin-injection-test-token", "Idempotency-Key": identifier()}
            value = {"priority": "P3", "service": "pay-api", "environment": "production"}
            self.assertEqual(client.post('/api/ops/injections', json=value).status_code, 401)
            self.assertEqual(client.post('/api/ops/injections', json=value, headers={**headers, "Authorization": "Bearer viewer-injection-test-token"}).status_code, 403)
            self.assertEqual(client.post('/api/ops/injections', json={**value, 'priority':'P4'}, headers=headers).status_code, 422)
            options = client.get('/api/ops/injection-options', headers=headers).json()
            self.assertEqual([item['priority'] for item in options['scenarios']], ['P0','P1','P2','P3'])
            result = client.post('/api/ops/injections', json=value, headers=headers).json()
            self.assertEqual(result['incident']['priority'], 'P3')
            for _ in range(2):
                self.assertEqual(len(client.get('/api/ops/injections', headers=headers).json()['items']), 1)
                self.assertEqual(len(client.get('/api/ops/injections/'+result['id'], headers=headers).json()['logs']), 13)
            other = {"Authorization": "Bearer other-injection-test-token"}
            self.assertEqual(client.get('/api/ops/injections', headers=other).json()['items'], [])
            self.assertEqual(client.get('/api/ops/injections/'+result['id'], headers=other).status_code, 404)
            self.assertEqual(len(self.s.get_incident('t', result['incident']['id'])['tasks']), 1)
