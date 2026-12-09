import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import ValidationError

from ops.auth import Auth
from ops.core import OpsError, identifier
from ops.db import Database
from ops.models import AnalysisReport, Conclusion, Review, Settings
from ops.service import OpsService
from services.ops_api import create_app

TEST_URL = os.getenv("OPS_TEST_DATABASE_URL")


@unittest.skipUnless(TEST_URL, "OPS_TEST_DATABASE_URL must name an isolated PostgreSQL test database")
class OpsDatabaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = "test_ops_" + uuid4().hex
        cls.db = Database(TEST_URL, cls.schema, connections=20, statement_ms=10000)
        cls.db.initialize()

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(TEST_URL) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)))

    def setUp(self):
        with self.db.transaction() as conn:
            tables = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname=%s", (self.schema,)).fetchall()
            conn.execute(sql.SQL("TRUNCATE {} CASCADE").format(sql.SQL(",").join(sql.Identifier(row["tablename"]) for row in tables)))
        self.time = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
        self.s = OpsService(self.db, lambda: self.time)
        for id in ("payment", "database", "triage"):
            self.save("teams", id, {"name": id, "description": id + " service operations"})
        for id, team in (("alice", "payment"), ("bob", "payment"), ("dba", "database"), ("triager", "triage")):
            self.save("operators", id, {"name": id, "team_id": team, "description": team + " maintainer"})
        self.save("services", "pay-api", {"name": "Payment API", "owner_team_id": "payment", "tier": "core"})
        for team, person, backup in (("payment", "alice", "bob"), ("database", "dba", None), ("triage", "triager", None)):
            self.save("oncall", team, {"team_id": team, "environment": "production",
                                     "starts_at": (self.time-timedelta(days=1)).isoformat(),
                                     "ends_at": (self.time+timedelta(days=1)).isoformat(), "primary": person, "backup": backup})
        self.set_settings(fallback_team_id="triage", emergency_operator_ids=["triager"])

    def save(self, kind, id, value):
        with self.db.transaction() as conn:
            current = self.s.catalog(conn, "t").get(kind, {}).get(id)
        merged = {**(current["body"] if current else {}), **value}
        return self.s.save_catalog("t", kind, id, merged, current["version"] if current else 0, "admin", identifier())

    def set_settings(self, **values):
        with self.db.transaction() as conn:
            current = self.s.settings(conn, "t")
        return self.s.save_settings("t", {**current["body"], **values}, current["version"], "admin", identifier())

    def alert(self, **values):
        return {"source": "monitor", "source_event_id": identifier(), "fingerprint": identifier(),
                "service": "pay-api", "environment": "production", "severity": "error", "summary": "Payment failure",
                "occurred_at": self.time.isoformat(), "impact": "limited", "trace_ids": ["trace-1"], **values}

    def incident(self, **values):
        return self.s.ingest("t", self.alert(**values))["incident"]

    def claim(self, kind="rca"):
        task = self.s.claim_task("worker", kind)
        self.assertIsNotNone(task)
        self.s.mark_sending("t", task["id"], "worker", task["run_epoch"])
        self.s.update_run("t", task["id"], "worker", task["run_epoch"], "running", "message-1")
        return self.s.get_task("t", task["id"])

    def tool(self, task, name, **params):
        return self.s.execute_tool("t", task["id"], task["owner"], task["run_epoch"], name, params, identifier())

    def logs(self):
        rows = []
        for position, level, text, trace in (
            (10, "INFO", "pool active=100 idle=0", None),
            (100, "ERROR", "database connection timeout\n  at acquire_connection()", "trace-1"),
            (1000, "WARN", "connection waits remain high", "different-request"),
        ):
            rows.append({"source": "logs", "record_id": f"log-{position}", "service": "pay-api", "environment": "production",
                         "instance": "pod-7", "stream": "stderr", "position": position, "occurred_at": self.time.isoformat(),
                         "level": level, "text": text, "trace_id": trace, "span_id": "span-payment"})
        self.s.ingest_observability("t", "logs", rows)
        return rows

    def make_report(self, task):
        self.logs()
        evidence = self.tool(task, "search_logs", level="ERROR")
        body = {"outcome": "supported_hypotheses", "summary": "Database connection timeout",
                "hypotheses": [{"statement": "Request timed out waiting for a database connection",
                                "evidence_ids": [evidence["lines"][0]["id"]], "explanation": "The cited error records a connection timeout"}],
                "handling": "Check database and connection pool state before mitigation", "gaps": []}
        return body

    def assert_code(self, code, function, *args, **kwargs):
        with self.assertRaises(OpsError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)


class OpsIncidentTests(OpsDatabaseCase):
    def test_priority_assignment_and_no_model_dependency(self):
        incident = self.incident(impact="widespread")
        self.assertEqual((incident["priority"], incident["primary_operator_id"]), ("P0", "alice"))
        current = self.s.get_incident("t", incident["id"])
        self.assertEqual(current["tasks"][0]["status"], "queued")
        self.assertEqual(current["notifications"][0]["status"], "pending")
        self.assertIsNone(current["acknowledged_at"])

    def test_duplicate_alert_is_atomic_under_concurrency(self):
        alert = self.alert()
        barrier = threading.Barrier(6)
        def ingest(_):
            barrier.wait()
            return self.s.ingest("t", alert)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(ingest, range(6)))
        self.assertEqual(len({r["incident"]["id"] for r in results}), 1)
        self.assertEqual(sum(not r["duplicate"] for r in results), 1)
        current = self.s.get_incident("t", results[0]["incident"]["id"])
        self.assertEqual(len(current["tasks"]), 1)
        self.assertEqual(len(current["notifications"]), 1)
        self.assert_code("IDEMPOTENCY_CONFLICT", self.s.ingest, "t", {**alert, "summary": "different"})

    def test_correlation_is_scoped_and_does_not_restart_analysis(self):
        alert = self.alert()
        first = self.s.ingest("t", alert)["incident"]
        second = self.s.ingest("t", {**alert, "source_event_id": identifier(), "impact": "widespread"})["incident"]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["priority"], "P0")
        self.assertEqual(len(self.s.get_incident("t", first["id"])["tasks"]), 1)
        other = self.s.ingest("t", {**alert, "source_event_id": identifier(), "environment": "staging"})["incident"]
        self.assertNotEqual(first["id"], other["id"])

    def test_critical_unknown_impact_is_provisional_p0(self):
        incident = self.incident(severity="critical", impact="unknown")
        self.assertEqual(incident["priority"], "P0")
        self.assertTrue(any(x.get("needs_verification") for x in incident["priority_basis"]))

    def test_same_precedence_team_conflict_uses_triage(self):
        for id, team in (("route-a", "payment"), ("route-b", "database")):
            self.save("policies", id, {"name": id, "kind": "routing", "conditions": {"all": []}, "team_id": team})
        incident = self.incident()
        self.assertEqual(incident["primary_operator_id"], "triager")
        self.assertEqual(incident["assignment_basis"]["gap"], "team_conflict")
        self.assertEqual({t["kind"] for t in self.s.get_incident("t", incident["id"])["tasks"]}, {"rca", "routing"})

    def test_backup_then_global_fallback_are_actual_people(self):
        self.save("operators", "alice", {"available": False})
        self.assertEqual(self.incident()["primary_operator_id"], "bob")
        self.save("operators", "bob", {"active": False})
        incident = self.incident()
        self.assertEqual(incident["primary_operator_id"], "triager")
        self.assertEqual(incident["assignment_basis"]["gap"], "no_eligible_operator")

    def test_missing_all_configuration_remains_explicitly_unassigned(self):
        self.set_settings(fallback_team_id=None, emergency_operator_ids=[])
        incident = self.incident(service="unknown", severity="critical", impact="unknown")
        self.assertIsNone(incident["primary_operator_id"])
        self.assertEqual(incident["assignment_source"], "unassigned_critical")
        self.assertEqual(self.s.get_incident("t", incident["id"])["notifications"][0]["kind"], "configuration_failure")

    def test_rule_validation_overlap_versions_and_preview(self):
        self.assert_code("INVALID_RULE", self.save, "policies", "bad", {"name": "bad", "kind": "priority",
                         "conditions": {"field": "shipment.country", "op": "eq", "value": "CN"}, "priority": "P0"})
        self.assert_code("SCHEDULE_OVERLAP", self.save, "oncall", "overlap",
                         {"team_id": "payment", "environment": "production", "starts_at": self.time.isoformat(),
                          "ends_at": (self.time+timedelta(hours=1)).isoformat(), "primary": "bob"})
        self.assert_code("VERSION_CONFLICT", self.s.save_catalog, "t", "teams", "payment", {"name": "changed"}, 0, "admin", identifier())
        before = self.s.list_catalog("t", "policies")
        result = self.s.preview_policy("t", {"kind": "priority", "name": "P0", "priority": "P0", "conditions": {"all": []}},
                                       [self.alert()], self.time)
        self.assertEqual(result["items"][0]["priority"], "P0")
        self.assertEqual(self.s.list_catalog("t", "policies"), before)

    def test_acknowledge_and_handoff_keep_responsibility_until_acceptance(self):
        incident = self.incident()
        self.assert_code("FORBIDDEN", self.s.acknowledge, "t", incident["id"], "bob", 1, identifier())
        key = identifier()
        ack = self.s.acknowledge("t", incident["id"], "alice", 1, key)
        self.assertEqual(ack, self.s.acknowledge("t", incident["id"], "alice", 1, key))
        handoff = self.s.handoff("t", incident["id"], {"expected_version": 1, "team_id": "database", "operator_id": "dba", "reason": "DB investigation"},
                                 "alice", identifier())
        self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "alice")
        self.assert_code("FORBIDDEN", self.s.accept_handoff, "t", handoff["id"], "bob", identifier())
        accepted = self.s.accept_handoff("t", handoff["id"], "dba", identifier())
        self.assertEqual(accepted["primary_operator_id"], "dba")
        self.assertIsNotNone(accepted["acknowledged_at"])
        self.assertEqual(accepted["opened_at"], ack["opened_at"])

    def test_manual_assignment_does_not_reset_response_deadline(self):
        incident = self.incident()
        self.time += timedelta(seconds=60)
        updated = self.s.assign("t", incident["id"], {"expected_version": 1, "team_id": "payment", "operator_id": "bob", "reason": "coverage"},
                                "admin", identifier(), True)
        self.assertEqual(datetime.fromisoformat(updated["next_escalation_at"]), incident["next_escalation_at"])
        self.assertTrue(updated["manual_pinned"])

    def test_lifecycle_requires_ack_and_cancels_queued_ai(self):
        incident = self.incident()
        self.assert_code("ACK_REQUIRED", self.s.transition, "t", incident["id"],
                         {"expected_version": 1, "status": "in_progress", "note": "start"}, "alice", identifier())
        ack = self.s.acknowledge("t", incident["id"], "alice", 1, identifier())
        resolved = self.s.transition("t", incident["id"], {"expected_version": ack["version"], "status": "resolved", "note": "service restored"},
                                    "alice", identifier())
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(self.s.get_incident("t", incident["id"])["tasks"][0]["status"], "cancelled")


class OpsAnalysisTests(OpsDatabaseCase):
    def test_model_tool_numeric_bounds_match_backend_validation(self):
        from ops.tool_contract import schemas
        self.set_settings(ai_max_queries=100)
        self.incident()
        task = self.claim()
        self.logs()
        snapshot = self.tool(task, "search_logs", level="ERROR")
        for name, parameter, values, extra in (
            ("read_evidence_snapshot", "line", [0, 1], {"snapshot_id": snapshot["snapshot_id"]}),
            ("search_logs", "limit", [0, 1, 50, 51], {}),
            ("get_trace", "limit", [0, 1, 100, 101], {"trace_id": "trace-1"}),
            ("search_logs", "offset", [-1, 0, 10000, 10001], {}),
            ("read_log_context", "before", [-1, 0, 50, 51], {"evidence_id": snapshot["lines"][0]["id"]}),
        ):
            contract = schemas()[name]["parameters"]["properties"][parameter]
            for value in values:
                with self.subTest(tool=name, parameter=parameter, value=value):
                    model_allowed = contract.get("minimum", float("-inf")) <= value <= contract.get("maximum", float("inf"))
                    try:
                        self.tool(task, name, **extra, **{parameter: value})
                        backend_allowed = True
                    except OpsError as error:
                        self.assertEqual(error.code, "QUERY_LIMIT")
                        backend_allowed = False
                    self.assertEqual(model_allowed, backend_allowed, "Model-visible bounds must agree with the tool endpoint")

    def test_logs_context_includes_other_traces_and_sparse_positions(self):
        self.incident()
        task = self.claim()
        self.logs()
        errors = self.tool(task, "search_logs", level="ERROR")
        context = self.tool(task, "read_log_context", evidence_id=errors["lines"][0]["id"], before=1, after=1)
        self.assertEqual([line["body"]["text"] for line in context["lines"]],
                         ["pool active=100 idle=0", "database connection timeout", "  at acquire_connection()", "connection waits remain high"])
        self.assertIsNone(context["lines"][0]["body"]["trace_id"])
        self.assertEqual(context["lines"][-1]["body"]["trace_id"], "different-request")

    def test_trace_follows_spans_across_services_but_not_environments(self):
        self.incident()
        task = self.claim()
        self.s.ingest_observability("t", "spans", [
            {"trace_id": "trace-1", "span_id": "span-1", "service": "pay-api", "environment": "production", "name": "POST /pay",
             "started_at": self.time.isoformat(), "ended_at": self.time.isoformat(), "status": "ERROR"},
            {"trace_id": "trace-1", "span_id": "span-2", "parent_span_id": "span-1", "service": "database", "environment": "production",
             "name": "query", "started_at": self.time.isoformat(), "ended_at": self.time.isoformat(), "status": "ERROR"},
            {"trace_id": "trace-1", "span_id": "span-3", "service": "private", "environment": "staging", "name": "private",
             "started_at": self.time.isoformat(), "ended_at": self.time.isoformat(), "status": "OK"},
        ])
        trace = self.tool(task, "get_trace", trace_id="trace-1")
        self.assertEqual({x["service"] for x in trace["spans"]}, {"pay-api", "database"})
        self.assertEqual(self.tool(task, "search_logs", service="database")["total_lines"], 0)
        self.assert_code("SCOPE_DENIED", self.tool, task, "search_logs", service="private")
        self.assert_code("SCOPE_DENIED", self.tool, task, "get_trace", trace_id="other-trace")

    def test_report_requires_real_evidence_from_same_task(self):
        self.incident()
        task = self.claim()
        body = self.make_report(task)
        bad = {**body, "hypotheses": [{**body["hypotheses"][0], "evidence_ids": ["invented"]}]}
        self.assert_code("EVIDENCE_INVALID", self.s.submit_report, "t", task["id"], "worker", task["run_epoch"], bad)
        self.assert_code("TOOL_FORBIDDEN", self.tool, task, "submit_routing_proposal", decision="abstain", explanation="no data")
        result = self.s.submit_report("t", task["id"], "worker", task["run_epoch"], body)
        self.assertEqual(result, self.s.submit_report("t", task["id"], "worker", task["run_epoch"], body))
        report = self.s.get_report("t", result["report_id"])
        self.assertEqual(report["evidence"][0]["body"]["text"], "database connection timeout")
        self.assertEqual(self.s.get_task("t", task["id"])["status"], "succeeded")
        self.assert_code("NOT_FOUND", self.s.get_report, "other-tenant", result["report_id"])

    def test_snapshot_is_immutable_and_secrets_redacted(self):
        self.incident()
        task = self.claim()
        rows = self.logs()
        rows[0]["text"] = "password=super_secret authorization: Bearer ABCDEF"
        rows[0]["record_id"] = "secret"
        rows[0]["position"] = 5
        self.s.ingest_observability("t", "logs", [rows[0]])
        result = self.tool(task, "search_logs")
        first = result["lines"][0]
        self.assertNotIn("super_secret", first["body"]["text"])
        self.assertNotIn("ABCDEF", first["body"]["text"])
        self.assertEqual(self.s.get_evidence("t", first["id"])["body"], first["body"])
        self.assert_code("IMMUTABLE_SOURCE", self.s.ingest_observability, "t", "logs", [{**rows[0], "text": "changed"}])

    def test_insufficient_evidence_has_no_fabricated_root(self):
        self.incident()
        task = self.claim()
        body = {"outcome": "insufficient_evidence", "summary": "No matching logs", "handling": "Inspect logging pipeline", "gaps": ["Missing current logs"]}
        result = self.s.submit_report("t", task["id"], "worker", task["run_epoch"], body)
        self.assertEqual(result["status"], "insufficient_evidence")
        with self.assertRaises(ValidationError):
            AnalysisReport.model_validate({**body, "outcome": "supported_hypotheses"})

    def test_reject_and_rewrite_preserves_ai_and_never_retriggers(self):
        incident = self.incident()
        task = self.claim()
        original = self.make_report(task)
        result = self.s.submit_report("t", task["id"], "worker", task["run_epoch"], original)
        review = Review(report_version=1, expected_conclusion_version=0, decision="rejected",
                        root_cause="Confirmed slow query contention", handling="Optimized the query after investigation").document()
        rewritten = self.s.review_report("t", result["report_id"], review, "alice", identifier())
        self.assertEqual(rewritten["conclusion"]["origin"], "manual")
        current = self.s.get_incident("t", incident["id"])
        self.assertEqual(len(current["tasks"]), 1)
        self.assertEqual(current["conclusions"][0]["root_cause"], review["root_cause"])
        self.assertEqual(self.s.get_report("t", result["report_id"])["body"]["summary"], original["summary"])
        next_task = self.s.create_task("t", incident["id"], "rca", 2, "alice", identifier())
        self.assertNotEqual(next_task["session_id"], task["session_id"])
        claimed = self.claim()
        self.s.submit_report("t", claimed["id"], "worker", claimed["run_epoch"],
                             {"outcome": "insufficient_evidence", "summary": "Needs new logs", "handling": "Check sources", "gaps": ["No new logs"]})
        self.assertEqual(self.s.get_incident("t", incident["id"])["final_conclusion_id"], rewritten["conclusion"]["id"])
        self.assert_code("VERSION_CONFLICT", self.s.write_conclusion, "t", incident["id"],
                         Conclusion(expected_conclusion_version=0, root_cause="stale", handling="stale").document(), "alice", identifier())

    def test_accepting_report_does_not_resolve_incident(self):
        incident = self.incident()
        task = self.claim()
        result = self.s.submit_report("t", task["id"], "worker", task["run_epoch"], self.make_report(task))
        self.s.review_report("t", result["report_id"],
                             Review(report_version=1, expected_conclusion_version=0, decision="accepted").document(), "alice", identifier())
        current = self.s.get_incident("t", incident["id"])
        self.assertEqual(current["status"], "open")
        self.assertEqual(current["conclusions"][0]["origin"], "accepted_ai")


class OpsRecoveryTests(OpsDatabaseCase):
    def test_state_update_locks_incident_before_task_like_manual_close(self):
        incident = self.incident()
        task = self.claim()
        original = self.s.assert_run
        def check_order(*args, **kwargs):
            with self.db.transaction() as other:
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    other.execute("SELECT id FROM incidents WHERE id=%s FOR UPDATE NOWAIT", (incident["id"],))
            return original(*args, **kwargs)
        self.s.assert_run = check_order
        self.s.update_run("t", task["id"], "worker", task["run_epoch"], "running")

    def test_terminal_result_can_be_reconciled_without_new_analysis(self):
        self.incident()
        task = self.claim()
        report = self.tool(task, "submit_analysis_report", outcome="insufficient_evidence", summary="Missing logs",
                           handling="Collect logs", gaps=["No logs in window"])
        status = self.tool(task, "get_operation_status")
        self.assertEqual(status["result_id"], report["report_id"])

    def test_concurrent_task_claim_has_one_owner(self):
        incident = self.incident()
        barrier = threading.Barrier(8)
        def claim(i):
            barrier.wait()
            return self.s.claim_task("worker-" + str(i), "rca")
        with ThreadPoolExecutor(max_workers=8) as pool:
            claimed = [item for item in pool.map(claim, range(8)) if item]
        self.assertEqual(len(claimed), 1)
        duplicate = self.s.create_task("t", incident["id"], "rca", 1, "alice", identifier())
        self.assertEqual(duplicate["id"], claimed[0]["id"])
        self.assert_code("ALREADY_RUNNING", self.s.task_control, "t", duplicate["id"], "resume", "alice", identifier())

    def test_recovery_retains_session_and_rejects_old_epoch(self):
        self.incident()
        task = self.claim()
        self.s.update_run("t", task["id"], "worker", task["run_epoch"], "delivery_unknown", error="connection lost")
        self.s.task_control("t", task["id"], "resume", "alice", identifier())
        resumed = self.s.claim_task("new-worker", "rca")
        self.assertEqual((resumed["id"], resumed["session_id"], resumed["request_id"]),
                         (task["id"], task["session_id"], task["request_id"]))
        self.assertGreater(resumed["run_epoch"], task["run_epoch"])
        self.assert_code("DELIVERY_UNKNOWN", self.s.mark_sending, "t", task["id"], "new-worker", resumed["run_epoch"])
        self.assert_code("STALE_EXECUTION", self.s.heartbeat, "t", task["id"], "worker", task["run_epoch"])

    def test_progress_is_deduplicated_and_does_not_create_work(self):
        self.incident()
        task = self.claim()
        value = {"turn": 1, "step": 1}
        self.s.append_task_event("t", task["id"], "worker", 1, 0, "step/start", value)
        self.assertTrue(self.s.append_task_event("t", task["id"], "worker", 1, 0, "step/start", value)["duplicate"])
        self.assertEqual(self.s.get_task("t", task["id"])["step_count"], 1)
        self.assertEqual(len(self.s.task_events("t", task["id"])["items"]), 1)
        self.assert_code("EVENT_CONFLICT", self.s.append_task_event, "t", task["id"], "worker", 1, 0, "step/start", {"step": 2})

    def test_budget_and_cancel_prevent_tool_execution(self):
        self.set_settings(ai_max_queries=1)
        self.incident()
        task = self.claim()
        self.tool(task, "get_incident")
        self.assert_code("BUDGET_EXHAUSTED", self.tool, task, "search_logs")
        self.s.task_control("t", task["id"], "cancel", "alice", identifier())
        self.assertTrue(self.s.heartbeat("t", task["id"], "worker", 1)["stop"])
        self.assert_code("CANCELLED", self.tool, task, "get_incident")

    def test_cumulative_model_usage_is_deduplicated_and_resume_keeps_budget(self):
        self.set_settings(ai_max_tokens=50000)
        self.incident()
        task = self.claim()
        self.s.append_task_event("t", task["id"], "worker", 1, 0, "assistant/message", {"total_tokens": 30000})
        self.s.append_task_event("t", task["id"], "worker", 1, 0, "assistant/message", {"total_tokens": 30000})
        self.assertEqual(self.s.get_task("t", task["id"])["token_count"], 30000)
        self.s.update_run("t", task["id"], "worker", 1, "failed", error="interrupted")
        self.s.task_control("t", task["id"], "resume", "alice", identifier())
        resumed = self.s.claim_task("recovered", "rca")
        self.assertEqual(resumed["token_count"], 30000)
        self.assertEqual(resumed["budget"]["max_tokens"], 50000)
        self.s.append_task_event("t", task["id"], "recovered", 2, 1, "assistant/message", {"total_tokens": 20000})
        self.assertTrue(self.s.heartbeat("t", task["id"], "recovered", 2)["budget_exhausted"])
        self.assert_code("BUDGET_EXHAUSTED", self.tool, resumed, "search_logs")

    def test_ai_routing_uses_current_eligibility_and_manual_ownership(self):
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="held-out-routing-v1")
        incident = self.incident(service="unregistered")
        task = self.claim("routing")
        refs = self.tool(task, "search_responsibilities", query="payment")
        team = next(row for row in refs["items"] if row["kind"] == "teams")
        self.s.acknowledge("t", incident["id"], "triager", 1, identifier())
        result = self.s.submit_proposal("t", task["id"], "worker", 1,
                                       {"decision": "recommend", "team_id": "payment", "operator_id": "alice",
                                        "basis_ids": [team["basis_id"]], "explanation": "Payment service responsibilities"})
        self.assertEqual(result["reason"], "handoff_required")
        self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "triager")

    def test_ai_can_auto_route_unclaimed_non_p0_with_evaluation_gate(self):
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="held-out-routing-v1")
        incident = self.incident(service="unregistered")
        task = self.claim("routing")
        refs = self.tool(task, "search_responsibilities", query="payment")
        team = next(row for row in refs["items"] if row["kind"] == "teams")
        result = self.s.submit_proposal("t", task["id"], "worker", 1,
                                       {"decision": "recommend", "team_id": "payment", "operator_id": "alice",
                                        "basis_ids": [team["basis_id"]], "explanation": "Confirmed team responsibility"})
        self.assertTrue(result["applied"])
        self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "alice")


class OpsNotificationTests(OpsDatabaseCase):
    def test_p0_notification_and_upgrade_work_with_ai_unavailable(self):
        incident = self.incident(impact="widespread")
        sent = []
        class Transport:
            def send(inner, job):
                # A new transaction can acquire the row while the network adapter is running.
                with self.db.transaction() as conn:
                    conn.execute("SELECT id FROM notification_jobs WHERE id=%s FOR UPDATE NOWAIT", (job["id"],))
                sent.append(job)
                return {"receipt_id": "receipt-" + job["id"]}
        self.assertEqual(self.s.deliver_next("p0", Transport()), "provider_accepted")
        self.assertEqual(sent[0]["recipient_id"], "alice")
        self.assertEqual(self.s.get_incident("t", incident["id"])["tasks"][0]["status"], "queued")
        self.time += timedelta(seconds=121)
        restarted = OpsService(self.db, lambda: self.time)
        self.assertEqual(restarted.escalate_due("p0"), 1)
        self.assertEqual(restarted.escalate_due("p0"), 0)
        self.assertEqual(restarted.deliver_next("p0", Transport()), "provider_accepted")
        self.assertIn(sent[-1]["recipient_id"], ("bob", "triager"))
        self.s.acknowledge("t", incident["id"], "alice", 1, identifier())
        self.time += timedelta(hours=1)
        self.assertEqual(restarted.escalate_due("p0"), 0)

    def test_standard_notification_block_does_not_block_p0_lane(self):
        self.incident()
        entered, release = threading.Event(), threading.Event()
        class SlowTransport:
            def send(inner, job):
                entered.set()
                release.wait(5)
                return {"receipt_id": "slow"}
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.s.deliver_next, "standard", SlowTransport())
            self.assertTrue(entered.wait(2))
            try:
                self.incident(impact="widespread")
                class FastTransport:
                    def send(inner, job):
                        return {"receipt_id": "p0"}
                self.assertEqual(self.s.deliver_next("p0", FastTransport()), "provider_accepted")
                self.assertFalse(future.done())
            finally:
                release.set()
            future.result(2)

    def test_notification_failure_is_retryable_without_losing_deadline(self):
        incident = self.incident(impact="widespread")
        class BrokenTransport:
            def send(self, job):
                raise TimeoutError("no receipt")
        self.assertEqual(self.s.deliver_next("p0", BrokenTransport()), "pending")
        current = self.s.get_incident("t", incident["id"])
        self.assertEqual(current["next_escalation_at"], incident["next_escalation_at"])
        self.assertEqual(current["notifications"][0]["attempt"], 1)


class OpsApiTests(OpsDatabaseCase):
    def setUp(self):
        super().setUp()
        self.auth = Auth({
            "admin-token-for-ops-tests": {"tenant": "t", "actor": "admin", "roles": ["admin"]},
            "alice-token-for-ops-tests": {"tenant": "t", "actor": "alice", "roles": ["responder"]},
            "other-tenant-test-token": {"tenant": "other", "actor": "admin", "roles": ["admin"]},
        }, "worker-token-for-ops-tests")
        self.client = self.enterContext(TestClient(create_app(self.s, self.auth, migrate=False)))
        self.headers = {"Authorization": "Bearer admin-token-for-ops-tests"}

    def test_current_identity_requires_user_token_and_does_not_expose_credentials(self):
        self.assertEqual(self.client.get("/api/ops/me").status_code, 401)
        self.assertEqual(self.client.get("/api/ops/me", headers={"Authorization": "Bearer worker-token-for-ops-tests"}).status_code, 401)
        response = self.client.get("/api/ops/me", headers={"Authorization": "Bearer alice-token-for-ops-tests"})
        self.assertEqual(response.json(), {"tenant": "t", "actor": "alice", "roles": ["responder"]})
        self.assertNotIn("token", response.text)

    def test_api_auth_tenant_scope_validation_and_openapi(self):
        self.assertEqual(self.client.get("/api/ops/incidents").status_code, 401)
        self.assertEqual(self.client.get("/api/ops/health").json(), {"ready": True, "ai_required": False})
        created = self.client.post("/api/ops/alerts", json=self.alert(impact="widespread"), headers=self.headers)
        self.assertEqual(created.status_code, 200, created.text)
        id = created.json()["incident"]["id"]
        self.assertEqual(self.client.get("/api/ops/incidents/"+id, headers={"Authorization": "Bearer other-tenant-test-token"}).status_code, 404)
        self.assertEqual(self.client.post("/api/ops/alerts", json={**self.alert(), "tenant": "other"}, headers=self.headers).status_code, 422)
        self.assertEqual(self.client.post("/internal/ops/tasks/claim", json={"worker_id": "x"}, headers=self.headers).status_code, 401)
        schema = self.client.get("/openapi.json").json()
        self.assertIn("/api/ops/reports/{id}/reviews", schema["paths"])

    def test_http_ack_and_task_polling_are_not_model_triggers(self):
        incident = self.incident()
        header = {"Authorization": "Bearer alice-token-for-ops-tests", "Idempotency-Key": identifier()}
        result = self.client.post(f"/api/ops/incidents/{incident['id']}/acknowledge", json={"expected_version": 1}, headers=header)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "in_progress")
        task_id = self.s.get_incident("t", incident["id"])["tasks"][0]["id"]
        for _ in range(3):
            self.assertEqual(self.client.get(f"/api/ops/ai-tasks/{task_id}/events", headers=header).json()["items"], [])
        self.assertEqual(self.s.get_task("t", task_id)["run_epoch"], 0)
