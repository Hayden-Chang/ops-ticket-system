"""Run the actual pinned Harness against a deterministic Messages-protocol fixture.

Only the model provider is a stub. SDK, plugin, native loop, tool calls, HTTP API,
PostgreSQL, evidence and result commits are real.
"""
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import timedelta

import httpx

import uvicorn

from ops.auth import Auth
from ops.harness import HarnessRunner, WorkerAPI, projection
from ops.notifications import WebhookTransport
from ops.tool_contract import schemas
from services.ops_api import create_app
from test_ops_backend import OpsDatabaseCase

WORKER_TOKEN = "harness-test-worker-token-only"


@contextmanager
def live_api(service):
    auth = Auth({"harness-test-admin-token": {"tenant": "t", "actor": "admin", "roles": ["admin"]}}, WORKER_TOKEN)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(service, auth), log_level="error"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError("API failed to start")
    api = WorkerAPI(f"http://127.0.0.1:{sock.getsockname()[1]}", WORKER_TOKEN)
    try:
        yield api
    finally:
        api.close()
        server.should_exit = True
        thread.join(5)
        sock.close()


class ModelFixture:
    def __init__(self, mode="rca", pause_step=None):
        self.requests, self.mode = [], mode
        self.pause_step = pause_step
        self.blocked, self.release = threading.Event(), threading.Event()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.requests.append(body)
                try:
                    if len(fixture.requests) == fixture.pause_step:
                        fixture.blocked.set()
                        fixture.release.wait(15)
                    tool, arguments = fixture.answer(body)
                    events = [
                        ("message_start", {"type": "message_start", "message": {"id": "msg-fixture", "type": "message", "role": "assistant", "model": "ops-fixture", "content": [], "usage": {"input_tokens": 10, "output_tokens": 0}}}),
                        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "call-" + str(len(fixture.requests)), "name": tool, "input": {}}}),
                        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": json.dumps(arguments)}}),
                        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 20}}),
                        ("message_stop", {"type": "message_stop"}),
                    ]
                    payload = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as error:
                    fixture.error = repr(error)
                    self.send_error(500, str(error))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    def __enter__(self):
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def results(self, body):
        found = []
        def walk(value):
            if isinstance(value, dict):
                if value.get("type") == "tool_result":
                    content = value.get("content", [])
                    text = content if isinstance(content, str) else "\n".join(x.get("text", "") for x in content)
                    try:
                        found.append(json.loads(text))
                    except ValueError:
                        pass
                for nested in value.values():
                    walk(nested)
            elif isinstance(value, list):
                for item in value:
                    walk(item)
        walk(body)
        return found

    def answer(self, body):
        step = len(self.requests)
        if step == 1:
            return "load_ops_skill", {}
        if step == 2:
            return "get_incident", {}
        if self.mode == "routing":
            if step == 3:
                return "search_responsibilities", {"query": "payment"}
            if step == 4:
                return "get_oncall", {"team_id": "payment"}
            refs = [item for r in self.results(body) for item in r.get("items", []) if item.get("kind") == "teams"]
            return "submit_routing_proposal", {"decision": "recommend", "team_id": "payment", "operator_id": "alice",
                    "basis_ids": [refs[0]["basis_id"]], "explanation": "Payment team responsibility and current on-call match"}
        if step == 3:
            return "search_logs", {"level": "ERROR"}
        evidence = next(r["lines"][0]["id"] for r in self.results(body) if r.get("lines"))
        if step == 4:
            return "read_log_context", {"evidence_id": evidence, "before": 1, "after": 1}
        if step == 5:
            return "get_trace", {"trace_id": "trace-1"}
        return "submit_analysis_report", {"outcome": "supported_hypotheses", "summary": "Connection acquisition timed out",
                "hypotheses": [{"statement": "Connection pool pressure may cause acquisition timeouts", "evidence_ids": [evidence],
                                "explanation": "Timeout plus surrounding active=100 idle=0; underlying cause still needs confirmation",
                                "alternatives": ["A long-running transaction may hold connections"]}],
                "handling": "Inspect pool occupancy and long-running transactions", "gaps": ["Database-side logs unavailable"]}


@unittest.skipUnless(os.getenv("OPS_TEST_HARNESS") == "1", "Set OPS_TEST_HARNESS=1 for actual Harness integration")
class OpsHarnessTests(OpsDatabaseCase):
    def test_duplicate_driver_rejects_without_failing_active_task(self):
        import fcntl
        self.incident()
        task = self.s.claim_task("same-worker", "rca")
        with live_api(self.s) as api, tempfile.TemporaryDirectory() as root:
            directory = Path(root) / task["id"]
            directory.mkdir()
            with (directory / "runner.lock").open("w+") as lock:
                lock.write(json.dumps({"worker_id": task["owner"], "run_epoch": task["run_epoch"]}))
                lock.flush()
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                HarnessRunner(api, root).run(task)
                self.assertEqual(self.s.get_task("t", task["id"])["status"], "starting")

    def test_p0_http_assignment_notification_and_escalation_while_model_is_blocked(self):
        ordinary = self.incident()
        receipts = []
        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_POST(self):
                receipts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                response = json.dumps({"receipt_id": "r-" + self.headers["Idempotency-Key"], "delivered": True}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
        receiver = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        thread = threading.Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        try:
            with live_api(self.s) as api, ModelFixture(pause_step=1) as model, tempfile.TemporaryDirectory() as root:
                runner = HarnessRunner(api, root, model="ops-fixture", extra_env={"DEEPSEEK_BASE_URL": model.url, "DEEPSEEK_API_KEY": "test-only"})
                execution = threading.Thread(target=lambda: runner.run_once("blocked-model"), daemon=True)
                execution.start()
                self.assertTrue(model.blocked.wait(8))
                timings = []
                with httpx.Client(base_url=api.url, headers={"Authorization": "Bearer harness-test-admin-token"}, timeout=5) as client:
                    for i in range(5):
                        start = time.perf_counter()
                        response = client.post("/api/ops/alerts", json=self.alert(impact="widespread"))
                        self.assertEqual(response.status_code, 200, response.text)
                        p0 = response.json()["incident"]
                        self.assertEqual(p0["priority"], "P0")
                        self.assertEqual(p0["primary_operator_id"], "alice")
                        timings.append(time.perf_counter()-start)
                transport = WebhookTransport(f"http://127.0.0.1:{receiver.server_port}/notify")
                for _ in range(5):
                    self.assertEqual(self.s.deliver_next("p0", transport), "delivered")
                self.time += timedelta(seconds=121)
                self.assertEqual(self.s.escalate_due("p0"), 5)
                self.assertEqual(self.s.deliver_next("p0", transport), "delivered")
                self.assertLess(max(timings), 2, "P0 ingress unexpectedly waited for the blocked model")
                self.assertGreaterEqual(len(receipts), 6)
                output = Path("output/ops-backend")
                output.mkdir(parents=True, exist_ok=True)
                (output / "p0-fault-evidence.json").write_text(json.dumps({"scenario": "actual Harness blocked at model HTTP request",
                    "samples": len(timings), "ingress_ms": [round(t*1000, 2) for t in timings],
                    "notification_receipts": len(receipts), "escalations": 5, "threshold_ms": 2000}, indent=2))
                task = self.s.get_incident("t", ordinary["id"])["tasks"][0]
                self.s.task_control("t", task["id"], "cancel", "admin", "cancel-blocked", True)
                execution.join(12)
                model.release.set()
                self.assertFalse(execution.is_alive())
                self.assertEqual(self.s.get_task("t", task["id"])["status"], "cancelled")
        finally:
            receiver.shutdown()
            receiver.server_close()
            thread.join(2)

    def test_interrupted_harness_resumes_same_session_and_deduplicates_progress(self):
        self.incident()
        self.logs()
        class CutAfterLogs(HarnessRunner):
            def _post(runner, task, action, **data):
                result = super()._post(task, action, **data)
                if action == "events" and data.get("kind") == "tool/result" and "snapshot_id" in json.dumps(data):
                    raise RuntimeError("Injected host disconnect after log evidence was persisted")
                return result
        with live_api(self.s) as api, tempfile.TemporaryDirectory() as root:
            with ModelFixture(pause_step=4) as model:
                CutAfterLogs(api, root, model="ops-fixture", extra_env={"DEEPSEEK_BASE_URL": model.url, "DEEPSEEK_API_KEY": "test-only"}).run_once("interrupted")
            with self.db.transaction() as conn:
                before = conn.execute("SELECT * FROM ai_tasks WHERE kind='rca'").fetchone()
                count = conn.execute("SELECT count(*) AS n FROM evidence_snapshots WHERE task_id=%s", (before["id"],)).fetchone()["n"]
            self.assertEqual(before["status"], "failed")
            self.assertGreater(count, 0)
            self.s.task_control("t", before["id"], "resume", "admin", "resume-after-cut", True)
            with ModelFixture() as recovered_model:
                HarnessRunner(api, root, model="ops-fixture", extra_env={"DEEPSEEK_BASE_URL": recovered_model.url, "DEEPSEEK_API_KEY": "test-only"}).run_once("recovered")
            after = self.s.get_task("t", before["id"])
            self.assertEqual(after["status"], "succeeded", after["last_error"])
            self.assertEqual(after["session_id"], before["session_id"])
            self.assertEqual(after["request_id"], before["request_id"])
            self.assertEqual(after["run_epoch"], 2)
            with self.db.transaction() as conn:
                events = conn.execute("SELECT seq FROM ai_events WHERE task_id=%s ORDER BY seq", (before["id"],)).fetchall()
                self.assertEqual([r["seq"] for r in events], list(range(events[-1]["seq"] + 1)))
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM reports WHERE task_id=%s", (before["id"],)).fetchone()["n"], 1)

    def test_actual_harness_multistep_log_analysis(self):
        incident = self.incident()
        self.logs()
        with live_api(self.s) as api, ModelFixture() as model, tempfile.TemporaryDirectory() as root:
            runner = HarnessRunner(api, root, model="ops-fixture", extra_env={"DEEPSEEK_BASE_URL": model.url, "DEEPSEEK_API_KEY": "test-only"})
            task = runner.run_once("real-harness")
            result = self.s.get_task("t", task["id"])
            self.assertEqual(result["status"], "succeeded", result.get("last_error"))
            self.assertEqual(len(model.requests), 6, "Structured submission must conclude the native turn")
            report = self.s.get_report("t", result["result_id"])
            self.assertTrue(report["evidence"])
            self.assertGreaterEqual(result["step_count"], 6)
            self.assertGreater(result["token_count"], 0)
            names = {t["name"] for t in model.requests[0]["tools"]}
            self.assertNotIn("bash", names)
            self.assertIn("load_ops_skill", names)
            self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "alice")
            self.assertIsNone(runner.run_once("real-harness"))

    def test_actual_harness_routing_uses_tools_and_gate(self):
        self.set_settings(auto_route_enabled=True, auto_route_evaluation_id="fixture-reviewed-v1")
        incident = self.incident(service="unregistered-pay")
        with live_api(self.s) as api, ModelFixture("routing") as model, tempfile.TemporaryDirectory() as root:
            runner = HarnessRunner(api, root, model="ops-fixture", extra_env={"DEEPSEEK_BASE_URL": model.url, "DEEPSEEK_API_KEY": "test-only"})
            task = runner.run_once("real-harness", "routing")
            result = self.s.get_task("t", task["id"])
            self.assertEqual(result["status"], "succeeded", result.get("last_error"))
            self.assertEqual(len(model.requests), 5)
            self.assertEqual(self.s.get_incident("t", incident["id"])["primary_operator_id"], "alice")


class PluginContractTests(unittest.TestCase):
    def test_schema_matches_backend_models(self):
        file = Path(__file__).resolve().parents[1] / "plugins/dsh-ops-assistant/tool-schemas.json"
        self.assertEqual(json.loads(file.read_text()), schemas())

    def test_public_projection_excludes_hidden_reasoning(self):
        _, data = projection({"type": "assistant/message", "data": {"message": {"content": [
            {"type": "thinking", "thinking": "private deliberation"}, {"type": "text", "text": "Observed database timeout"}]},
            "usage": {"inputTokens": 3, "outputTokens": 4}}})
        self.assertEqual(data["summary"], "Observed database timeout")
        self.assertEqual(data["total_tokens"], 7)
