import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from ops.auth import Auth
from ops.core import identifier
from ops.models import AnalysisReport
from services.ops_api import create_app
from test_ops_backend import OpsDatabaseCase


class OpsBoundaryTests(OpsDatabaseCase):
    def test_escalation_recipient_can_take_over_once_without_waiting_for_original_owner(self):
        incident = self.incident(impact="widespread")
        self.time += timedelta(seconds=121)
        self.s.escalate_due("p0")
        class Transport:
            def send(self, job):
                return {"receipt_id": job["id"], "delivered": True}
        while self.s.deliver_next("p0", Transport()):
            pass
        with self.db.transaction() as conn:
            notice = conn.execute("SELECT id FROM notification_jobs WHERE incident_id=%s AND kind='escalation' AND recipient_id='bob'", (incident["id"],)).fetchone()
        claim = {"expected_version": 1, "notification_id": notice["id"]}
        self.assert_code("FORBIDDEN", self.s.claim_escalation, "t", incident["id"], "dba", claim, identifier())
        key = identifier()
        result = self.s.claim_escalation("t", incident["id"], "bob", claim, key)
        self.assertEqual(result["primary_operator_id"], "bob")
        self.assertEqual(result["status"], "in_progress")
        self.assertIsNone(result["next_escalation_at"])
        self.assertEqual(self.s.claim_escalation("t", incident["id"], "bob", claim, key), result)
        self.assert_code("ALREADY_CLAIMED", self.s.claim_escalation, "t", incident["id"], "bob", claim, identifier())

    def test_demo_bootstrap_uses_public_api_and_refuses_existing_organization(self):
        from ops.demo import seed
        auth = Auth({"empty-demo-admin-token": {"tenant": "demo", "actor": "admin", "roles": ["admin"]}}, "boundary-worker-token")
        with TestClient(create_app(self.s, auth)) as client:
            client.headers["Authorization"] = "Bearer empty-demo-admin-token"
            incident = seed(client, self.time)["incident"]
            self.assertEqual(incident["priority"], "P0")
            self.assertEqual(incident["primary_operator_id"], "oncall")
            with self.assertRaisesRegex(ValueError, "empty tenant"):
                seed(client, self.time)

    def test_source_p0_priority_is_preserved_without_model(self):
        incident = self.incident(severity="P0")
        self.assertEqual(incident["priority"], "P0")

    def test_parallel_observation_redelivery_is_idempotent(self):
        row = {"source": "logs", "record_id": "same", "service": "pay-api", "environment": "production",
               "instance": "instance-a", "stream": "stdout", "position": 1, "occurred_at": self.time.isoformat(),
               "level": "ERROR", "text": "timeout", "trace_id": "trace-1"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.s.ingest_observability("t", "logs", [row]), range(16)))
        self.assertEqual([r["accepted"] for r in results], [1] * 16)
        with self.db.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM log_records").fetchone()["n"], 1)

    def test_p0_ai_recommendation_is_never_automatically_applied(self):
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="reviewed-fixture")
        incident = self.incident(service="new-pay", severity="critical", impact="unknown")
        task = self.claim("routing")
        basis = self.tool(task, "search_responsibilities", query="payment")["items"][0]["basis_id"]
        result = self.tool(task, "submit_routing_proposal", decision="recommend", team_id="payment", operator_id="alice", basis_ids=[basis], explanation="Duty matches")
        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "p0_suggestion_only")
        self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "triager")

    def test_agent_cannot_choose_off_duty_operator(self):
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="reviewed-fixture")
        self.save("operators", "off-duty", {"name": "off-duty", "team_id": "payment"})
        self.incident(service="new-pay")
        task = self.claim("routing")
        basis = self.tool(task, "search_responsibilities", query="payment")["items"][0]["basis_id"]
        result = self.tool(task, "submit_routing_proposal", decision="recommend", team_id="payment", operator_id="off-duty", basis_ids=[basis], explanation="Skills match")
        self.assertEqual(result["reason"], "candidate_ineligible")

    def test_cross_task_citation_and_parameter_injection_are_rejected(self):
        incident = self.incident()
        self.logs()
        first = self.claim()
        evidence = self.tool(first, "search_logs")["lines"][0]["id"]
        self.s.create_task("t", incident["id"], "rca", 2, "admin", identifier(), True)
        second = self.claim()
        self.assert_code("EVIDENCE_INVALID", self.tool, second, "submit_analysis_report", outcome="supported_hypotheses", summary="bad",
                         hypotheses=[{"statement": "timeout", "evidence_ids": [evidence], "explanation": "foreign evidence"}], handling="inspect")
        self.assert_code("INVALID_TOOL_INPUT", self.tool, second, "search_logs", tenant="other")
        self.assert_code("TOOL_FORBIDDEN", self.tool, second, "submit_routing_proposal", decision="abstain", explanation="wrong task")

    def test_unconfirmed_and_future_cases_are_not_retrieved(self):
        self.incident()
        task = self.claim()
        base = {"title": "payment timeout", "service": "pay-api", "environment": "production", "occurred_at": self.time.isoformat(),
                "root_cause": "pool exhausted", "handling": "inspect pool",
                "resolved_team_id": "payment", "confirmed": True, "confirmed_at": self.time.isoformat()}
        self.save("cases", "past", base)
        self.save("cases", "future", {**base, "confirmed_at": (self.time+timedelta(days=1)).isoformat()})
        self.save("cases", "unconfirmed", {**base, "confirmed": False})
        result = self.tool(task, "search_incident_cases", query="payment")
        self.assertEqual([r["id"] for r in result["items"]], ["past"])

    def test_lease_reclaim_rejects_old_notification_ack(self):
        self.incident(impact="widespread")
        first = self.s.claim_notification("p0", "sender1")
        self.time += timedelta(seconds=31)
        second = self.s.claim_notification("p0", "sender2")
        self.assertEqual(first["id"], second["id"])
        self.assert_code("STALE_EXECUTION", self.s.finish_notification, first, {"receipt_id": "old"})
        self.assertEqual(self.s.finish_notification(second, {"receipt_id": "new"}), "provider_accepted")

    def test_http_review_rewrite_sse_cursor_and_process_isolation(self):
        incident = self.incident()
        task = self.claim()
        report = self.tool(task, "submit_analysis_report", outcome="insufficient_evidence", summary="missing logs", handling="collect logs", gaps=["No source"])
        for seq in range(3):
            self.s.append_task_event("t", task["id"], "worker", task["run_epoch"], seq, "step/start", {"step": seq})
        token = "ops-boundary-admin-token"
        auth = Auth({token: {"tenant": "t", "actor": "admin", "roles": ["admin"]}}, "boundary-worker-token")
        with TestClient(create_app(self.s, auth)) as client:
            headers = {"Authorization": "Bearer " + token, "Idempotency-Key": "review-http"}
            response = client.post(f'/api/ops/reports/{report["report_id"]}/reviews', headers=headers, json={"report_version": 1,
                "expected_conclusion_version": 0, "decision": "rejected", "reason": "DBA investigation", "root_cause": "Confirmed slow transaction",
                "handling": "Terminated blocking query after approval"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["conclusion"]["origin"], "manual")
            detail = client.get(f'/api/ops/incidents/{incident["id"]}', headers=headers).json()
            self.assertEqual(detail["conclusions"][0]["root_cause"], "Confirmed slow transaction")
            response = client.get(f'/api/ops/ai-tasks/{task["id"]}/stream', headers={**headers, "Last-Event-ID": "1"})
            self.assertIn("id: 2", response.text)
            self.assertNotIn("id: 0", response.text)
            self.assertEqual(client.get("/api/ops/metrics", headers=headers).status_code, 200)
            with patch.dict(os.environ, {"OPS_API_MODE": "public"}):
                self.assertEqual(client.post("/internal/ops/tasks/claim", json={"worker_id": "x"}).status_code, 404)
            with patch.dict(os.environ, {"OPS_API_MODE": "worker"}):
                self.assertEqual(client.get("/api/ops/incidents", headers=headers).status_code, 404)
