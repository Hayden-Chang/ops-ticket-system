"""Opt-in paid integration tests against the configured production model service.

No ModelFixture, model-output substitution, forced tool sequence, or expected
answer is supplied to the agent. Only incident/organization/log data is synthetic.
"""
import json
import os
import threading
import time
import unittest
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path

import httpx

from ops.core import identifier, serial, utcnow
from ops.harness import HarnessRunner
from ops.model_check import ModelSettings
from test_ops_backend import OpsDatabaseCase
from test_ops_harness import live_api


@unittest.skipUnless(os.getenv("OPS_TEST_REAL_MODEL") == "1", "Explicit OPS_TEST_REAL_MODEL=1 is required for paid model calls")
class OpsLiveModelTests(OpsDatabaseCase):
    def setUp(self):
        super().setUp()
        self.model_settings = ModelSettings.load(os.getenv("OPS_MODEL_ENV_FILE", ".env.ops"))
        self.started = time.monotonic()
        base = self.time
        self.s.now = lambda: base + timedelta(seconds=time.monotonic() - self.started)
        self.output = Path(os.getenv("OPS_LIVE_OUTPUT", "output/ops-live-model")) / self._testMethodName
        self.output.mkdir(parents=True, exist_ok=True, mode=0o700)

    def runner(self, api, cls=HarnessRunner):
        return cls(api, self.output / ("sessions-" + identifier()), model=self.model_settings.model,
                   extra_env=self.model_settings.harness_env())

    def evidence(self, task, label="result"):
        current = self.s.get_task("t", task["id"])
        events, after = [], -1
        while True:
            page = self.s.task_events("t", task["id"], after, 100)
            events.extend(page["items"])
            if len(page["items"]) < 100:
                break
            after = page["next"]
        report = None
        proposal = None
        if current["result_id"]:
            if task["kind"] == "rca":
                report = self.s.get_report("t", current["result_id"])
            else:
                with self.db.transaction() as conn:
                    proposal = conn.execute("SELECT body,application FROM routing_proposals WHERE task_id=%s", (task["id"],)).fetchone()
        result = serial({"verified_at": utcnow(), "provider": "deepseek-official", "endpoint": self.model_settings.base_url,
                         "model": self.model_settings.model, "runtime_version": version("deepseek-harness-sdk"),
                         "synthetic_inputs": True, "simulated_model": False, "elapsed_seconds": round(time.monotonic()-self.started, 3),
                         "task": current, "tool_calls": [{"seq": e["seq"], **e["body"]} for e in events if e["kind"] == "tool/call"],
                         "report": report, "proposal": proposal, "events": events})
        (self.output / (label + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        return result

    def seed_trace(self):
        self.logs()
        spans = []
        for id, parent, service in (("span-gateway", None, "gateway"), ("span-payment", "span-gateway", "pay-api"),
                                    ("span-db", "span-payment", "database")):
            spans.append({"trace_id": "trace-1", "span_id": id, "parent_span_id": parent, "service": service,
                          "environment": "production", "name": "request", "started_at": self.time.isoformat(),
                          "ended_at": (self.time+timedelta(milliseconds=800)).isoformat(), "status": "ERROR"})
        self.s.ingest_observability("t", "spans", spans)
        self.s.ingest_observability("t", "logs", [{"source": "db-logs", "record_id": "db-error-1", "service": "database",
          "environment": "production", "instance": "db-1", "stream": "server.log", "position": 30, "occurred_at": self.time.isoformat(),
          "level": "ERROR", "text": "connection refused: too many connections; current=100 max_connections=100", "trace_id": "trace-1", "span_id": "span-db"}])

    def seed_responsibilities(self):
        self.save("teams", "payment", {"name": "支付平台组", "description": "负责支付接口、退款、渠道接入；payment and refund API operations"})
        self.save("operators", "alice", {"name": "支付主班 Alice", "description": "维护 payment/refund API，处理支付接口告警"})
        self.save("cases", "refund-history", {"title": "refund-gateway 支付退款接口告警", "service": "refund-gateway",
          "environment": "production", "occurred_at": (self.time-timedelta(days=2)).isoformat(),
          "confirmed_at": (self.time-timedelta(days=1)).isoformat(), "resolved_team_id": "payment", "resolved_operator_id": "alice",
          "root_cause": "支付渠道超时", "handling": "支付组检查渠道健康并协调恢复", "confirmed": True})

    def assert_success(self, result):
        self.assertEqual(result["task"]["status"], "succeeded", result["task"]["last_error"])

    def review_generated_report(self, result, decision):
        report = result["report"]
        body = {"report_version": report["version"], "expected_conclusion_version": 0, "decision": decision}
        if decision == "rejected":
            body.update({"reason": "演示处理人补查后的人工改写", "root_cause": "人工确认数据库连接额度耗尽，更深层原因仍待核查",
                         "handling": "检查连接持有者和长事务，再经审批采取缓解措施"})
        with live_api(self.s) as api, httpx.Client(base_url=api.url,
                headers={"Authorization": "Bearer harness-test-admin-token"}, timeout=10) as client:
            response = client.post(f"/api/ops/reports/{report['id']}/reviews", json=body,
                                   headers={"Idempotency-Key": identifier()})
            response.raise_for_status()
            review = response.json()
            current = client.get(f"/api/ops/incidents/{result['task']['incident_id']}").json()
        self.assertEqual(review["conclusion"]["origin"], "manual" if decision == "rejected" else "accepted_ai")
        self.assertEqual(len(current["tasks"]), 1, "Reviewing a report must not trigger another model task")
        self.assertEqual(current["conclusion_version"], 1)
        self.assertEqual(self.s.get_report("t", report["id"])["body"], report["body"], "Original generated report is immutable")
        if decision == "rejected":
            self.assertEqual(current["conclusions"][0]["root_cause"], body["root_cause"])
        result["human_review"] = {"input": body, "response": review, "final_conclusion": current["conclusions"][0],
                                  "task_count_after_review": len(current["tasks"])}
        (self.output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")

    def test_root_cause_with_cross_service_trace_and_error_context(self):
        self.seed_trace()
        incident = self.incident(summary="支付接口失败：连接数据库时超时，请分析当前日志和完整请求链路")
        with live_api(self.s) as api:
            task = self.runner(api).run_once("live-rca", "rca")
        result = self.evidence(task)
        self.assert_success(result)
        names = {c["name"] for c in result["tool_calls"]}
        self.assertTrue({"get_trace", "search_logs", "read_log_context", "submit_analysis_report"} <= names, names)
        report = result["report"]
        actual_ids = {e["id"] for e in report["evidence"]}
        self.assertTrue({"pay-api", "database"} <= {e["body"]["service"] for e in report["evidence"]})
        self.assertTrue(report["body"]["hypotheses"])
        for h in report["body"]["hypotheses"]:
            self.assertTrue(set(h["evidence_ids"]) <= actual_ids)
        self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "alice")
        self.review_generated_report(result, "rejected")

    def test_unregistered_service_routes_using_real_model_and_current_oncall(self):
        self.seed_responsibilities()
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="isolated-live-model-test-only")
        incident = self.incident(service="refund-gateway", summary="支付退款接口 refund-gateway 告警，该服务尚未登记归属")
        self.assertEqual(incident["primary_operator_id"], "triager")
        with live_api(self.s) as api:
            task = self.runner(api).run_once("live-routing", "routing")
        result = self.evidence(task)
        self.assert_success(result)
        self.assertEqual(result["proposal"]["body"]["operator_id"], "alice")
        self.assertEqual(result["proposal"]["application"], {"applied": True, "reason": "applied"})
        self.assertTrue(result["proposal"]["body"]["basis_ids"])
        self.assertIn("get_oncall", {c["name"] for c in result["tool_calls"]})

    def test_missing_logs_produces_insufficient_evidence(self):
        self.incident(summary="支付接口偶发超时，目前没有任何日志或 trace 数据，请给出有证据的分析")
        with live_api(self.s) as api:
            task = self.runner(api).run_once("live-no-evidence", "rca")
        result = self.evidence(task)
        self.assertEqual(result["task"]["status"], "insufficient_evidence", result["task"]["last_error"])
        self.assertEqual(result["report"]["body"]["hypotheses"], [])
        self.assertTrue(result["report"]["body"]["gaps"])

    def test_p0_ingress_and_owner_are_protected_while_real_model_runs(self):
        self.seed_responsibilities()
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="isolated-live-model-test-only")
        incident = self.incident(service="refund-gateway", severity="P0", summary="P0 支付退款接口故障，归属尚未登记")
        with live_api(self.s) as api:
            task = self.s.claim_task("live-p0-routing", "routing")
            runner = self.runner(api)
            thread = threading.Thread(target=lambda: runner.run(serial(task)), daemon=True)
            thread.start()
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                current = self.s.get_task("t", task["id"])
                if (current["status"] == "running" and current["token_count"] > 0) or current["status"] in ("failed", "succeeded"):
                    break
                time.sleep(0.1)
            try:
                self.assertEqual(current["status"], "running", current["last_error"])
                self.assertGreater(current["token_count"], 0, "Wait for an actual model response before concurrent ingress")
                with httpx.Client(base_url=api.url, headers={"Authorization": "Bearer harness-test-admin-token"}, timeout=5) as client:
                    start = time.perf_counter()
                    response = client.post("/api/ops/alerts", json=self.alert(impact="widespread", summary="并发到达的第二条 P0"))
                    latency = time.perf_counter() - start
                    response.raise_for_status()
                    self.assertEqual(response.json()["incident"]["primary_operator_id"], "alice")
                    self.assertLess(latency, 2)
            finally:
                thread.join(200)
            self.assertFalse(thread.is_alive(), "Real model run exceeded task timeout")
        result = self.evidence(task)
        result["concurrent_p0_ingress_ms"] = round(latency*1000, 2)
        (self.output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
        self.assert_success(result)
        self.assertEqual(result["proposal"]["application"]["reason"], "p0_suggestion_only")
        self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "triager")

    def test_real_model_continues_same_session_after_host_interruption(self):
        self.seed_trace()
        self.incident(summary="支付服务数据库连接超时，请基于当前证据排查")
        class InterruptAfterLogs(HarnessRunner):
            def _post(runner, task, action, **data):
                value = super()._post(task, action, **data)
                if action == "events" and data.get("kind") == "tool/result" and "snapshot_id" in json.dumps(data):
                    raise RuntimeError("Injected host interruption after real model retrieved logs")
                return value
        with live_api(self.s) as api:
            first = self.runner(api, InterruptAfterLogs)
            task = first.run_once("live-interrupted", "rca")
            before = self.evidence(task, "interrupted")
            self.assertEqual(before["task"]["status"], "failed")
            self.s.task_control("t", task["id"], "resume", "admin", identifier(), True)
            resumed = HarnessRunner(api, first.root, model=self.model_settings.model, extra_env=self.model_settings.harness_env())
            recovered_task = resumed.run_once("live-recovered", "rca")
        after = self.evidence(recovered_task)
        self.assert_success(after)
        self.assertEqual(after["task"]["id"], before["task"]["id"])
        self.assertEqual(after["task"]["session_id"], before["task"]["session_id"])
        self.assertEqual(after["task"]["run_epoch"], 2)
        with self.db.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM reports WHERE task_id=%s", (task["id"],)).fetchone()["n"], 1)
        self.assertIn("get_operation_status", {c["name"] for c in after["tool_calls"]})
        self.review_generated_report(after, "accepted")
