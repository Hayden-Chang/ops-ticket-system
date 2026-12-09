"""Isolated browser acceptance/demo: synthetic inputs, real backend and optional real AI.

Requires OPS_DATABASE_URL pointing at a dedicated database named ops_ui.
Never imports model fixtures or fabricates analysis reports.
"""
import argparse
import json
import os
from datetime import timedelta
from pathlib import Path

from ops.auth import Auth
from ops.core import identifier, serial, utcnow
from ops.db import Database
from ops.harness import HarnessRunner, WorkerAPI
from ops.model_check import ModelSettings
from ops.service import OpsService

ROOT = Path("output/ops-ui")
WORKER_TOKEN = "ops-ui-worker-demo-token"
TOKENS = {
    "ops-ui-admin-demo-token": {"tenant": "ui-demo", "actor": "admin", "roles": ["admin"]},
    "ops-ui-alice-demo-token": {"tenant": "ui-demo", "actor": "alice", "roles": ["responder"]},
    "ops-ui-bob-demo-token": {"tenant": "ui-demo", "actor": "bob", "roles": ["responder"]},
    "ops-ui-viewer-demo-token": {"tenant": "ui-demo", "actor": "observer", "roles": ["viewer"]},
}


def service():
    from urllib.parse import urlparse
    if urlparse(os.environ["OPS_DATABASE_URL"]).path != "/ops_ui":
        raise ValueError("UI lab requires the dedicated ops_ui database")
    db = Database(os.environ["OPS_DATABASE_URL"], "ops_ui_acceptance", connections=12)
    db.initialize()
    return OpsService(db)


def seed(s):
    tenant, now = "ui-demo", utcnow()
    if s.list_catalog(tenant, "teams")["items"]:
        raise ValueError("UI demo tenant must be empty; refusing to overwrite existing records")
    def save(kind, id, value):
        s.save_catalog(tenant, kind, id, value, 0, "admin", identifier())
    for id, name, desc in (("payment", "支付平台组", "负责支付接口、退款、渠道接入 payment and refund API"),
                           ("database", "数据平台组", "数据库与存储运维"), ("triage", "一线分诊组", "未登记服务的应急响应")):
        save("teams", id, {"name": name, "description": desc})
    for id, name, team in (("alice", "林知夏", "payment"), ("bob", "陈遇", "payment"), ("dba", "周竞", "database"), ("triager", "分诊值班员", "triage")):
        save("operators", id, {"name": name, "team_id": team, "description": "payment/refund API 维护" if team == "payment" else name + "值班响应"})
    for id, name in (("pay-api", "支付 API"), ("search-api", "查询 API")):
        save("services", id, {"name": name, "owner_team_id": "payment", "tier": "core" if id == "pay-api" else "standard"})
    for team, primary in (("payment", "alice"), ("database", "dba"), ("triage", "triager")):
        save("oncall", team, {"team_id": team, "environment": "production", "primary": primary,
                              **({"backup": "bob"} if team == "payment" else {}),
                              "starts_at": (now-timedelta(days=1)).isoformat(), "ends_at": (now+timedelta(days=7)).isoformat()})
    s.save_settings(tenant, {"fallback_team_id": "triage", "emergency_operator_ids": ["triager"]}, 0, "admin", identifier())
    save("cases", "refund-history", {"title": "退款服务渠道超时", "service": "refund-gateway", "environment": "production",
        "occurred_at": (now-timedelta(days=2)).isoformat(), "confirmed_at": (now-timedelta(days=1)).isoformat(), "confirmed": True,
        "resolved_team_id": "payment", "resolved_operator_id": "alice", "root_cause": "支付渠道超时", "handling": "支付团队协调渠道恢复"})
    logs = []
    for position, level, trace, text in (
        (100, "INFO", None, "connection_pool active=100 idle=0"),
        (101, "ERROR", "ui-payment-trace", "DatabasePoolTimeout: acquire connection exceeded 3000ms\n  at PaymentRepository.acquire_connection()"),
        (102, "WARN", "another-request", "connection waits remain high; queued_requests=64"),
        (103, "INFO", None, 'untrusted payload=<img src=x onerror="window.opsInjected=true">'),
    ):
        logs.append({"source": "app-collector", "record_id": "pay-"+str(position), "service": "pay-api", "environment": "production",
                     "instance": "pay-api-7f6d", "stream": "application.log", "position": position, "occurred_at": now.isoformat(),
                     "level": level, "text": text, "trace_id": trace, "span_id": "pay-span"})
    logs.append({"source": "db-collector", "record_id": "db-900", "service": "database", "environment": "production", "instance": "db-primary-01",
                 "stream": "server.log", "position": 900, "occurred_at": now.isoformat(), "level": "ERROR", "trace_id": "ui-payment-trace",
                 "span_id": "db-span", "text": "connection refused: too many connections; current=100 max_connections=100"})
    s.ingest_observability(tenant, "logs", logs)
    s.ingest_observability(tenant, "spans", [{"trace_id": "ui-payment-trace", "span_id": span, "parent_span_id": parent, "service": name,
        "environment": "production", "name": "request", "started_at": now.isoformat(), "ended_at": (now+timedelta(seconds=3)).isoformat(), "status": "ERROR"}
        for span, parent, name in (("gateway-span", None, "gateway"), ("pay-span", "gateway-span", "pay-api"), ("db-span", "pay-span", "database"))])
    def alert(title, severity, service="pay-api", trace="ui-payment-trace"):
        return s.ingest(tenant, {"source": "ui-demo", "source_event_id": identifier(), "fingerprint": identifier(), "service": service,
            "environment": "production", "severity": severity, "summary": title, "impact": "limited", "occurred_at": now.isoformat(), "trace_ids": [trace]})["incident"]
    cases = {
        "rewrite": alert("支付接口错误率持续升高", "P0"),
        "accept": alert("支付回调出现数据库连接超时", "P2"),
        "no_evidence": alert("查询接口延迟升高，待补充日志", "P2", "search-api", "missing-trace"),
        "routing": alert("退款服务告警，尚未登记服务归属", "P1", "refund-gateway", "refund-trace"),
    }
    for index in range(21):
        sample = alert(f"查询服务观察记录 {index+1:02d}", "P3", "search-api", "sample-trace")
        # Pagination fixtures should not consume model calls during acceptance.
        for task in s.get_incident(tenant, sample["id"])["tasks"]:
            s.task_control(tenant, task["id"], "cancel", "admin", identifier(), True)
    result = {"tenant": tenant, "api_url": "http://127.0.0.1:28110", "web_url": "http://127.0.0.1:28120/#/ops",
              "synthetic_inputs": True, "cases": {key: {"id": value["id"], "summary": value["summary"]} for key, value in cases.items()}}
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    (ROOT/"fixture.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps(result, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["seed", "serve", "worker", "run-ai", "export"])
    parser.add_argument("--kind", choices=["rca", "routing"], default="rca")
    parser.add_argument("--interrupt-after-log", action="store_true", help="Inject a host failure after a real log tool result")
    args = parser.parse_args()
    s = service()
    if args.action == "seed":
        seed(s)
    elif args.action == "serve":
        import uvicorn
        from services.ops_api import create_app
        uvicorn.run(create_app(s, Auth(TOKENS, WORKER_TOKEN)), host="127.0.0.1", port=28110, log_level="warning")
    elif args.action == "worker":
        import sys
        from services.ops_worker import main as worker_main
        settings = ModelSettings.load(".env.ops")
        os.environ.update(settings.harness_env())
        os.environ.update({"OPS_AI_MODEL": settings.model, "OPS_API_URL": "http://127.0.0.1:28110",
                           "OPS_WORKER_TOKEN": WORKER_TOKEN, "OPS_HARNESS_ROOT": str(ROOT/"harness")})
        print("Starting local UI analysis worker with " + settings.model, flush=True)
        sys.argv = [sys.argv[0], "ai"]
        worker_main()
    elif args.action == "run-ai":
        settings = ModelSettings.load(".env.ops")
        api = WorkerAPI("http://127.0.0.1:28110", WORKER_TOKEN)
        try:
            class InterruptAfterLog(HarnessRunner):
                injected = False
                def _post(self, task, action, **data):
                    result = super()._post(task, action, **data)
                    if action == "events" and data.get("kind") == "tool/result" and "snapshot_id" in json.dumps(data):
                        self.injected = True
                        raise RuntimeError("UI acceptance: injected host interruption after real log retrieval")
                    return result
            cls = InterruptAfterLog if args.interrupt_after_log else HarnessRunner
            runner = cls(api, ROOT/"harness", model=settings.model, extra_env=settings.harness_env())
            task = runner.run_once("ui-real-model", args.kind)
            if task:
                current = s.get_task("ui-demo", task["id"])
                print(json.dumps({key: current[key] for key in ("id", "kind", "status", "step_count", "token_count", "last_error")}, ensure_ascii=False))
                if args.interrupt_after_log:
                    if not runner.injected or current["status"] != "failed":
                        raise RuntimeError("Expected real model host interruption was not observed")
                elif current["status"] not in ("succeeded", "insufficient_evidence"):
                    raise RuntimeError("Real model task did not complete successfully")
        finally:
            api.close()
    else:
        fixture = json.loads((ROOT/"fixture.json").read_text())
        evidence = {}
        for key, value in fixture["cases"].items():
            incident = s.get_incident("ui-demo", value["id"])
            reports = [s.get_report("ui-demo", task["result_id"]) for task in incident["tasks"] if task["kind"] == "rca" and task["result_id"]]
            evidence[key] = {"incident": incident, "reports": reports}
        (ROOT/"backend-evidence.json").write_text(json.dumps(serial(evidence), ensure_ascii=False, indent=2)+"\n")
        print("Saved real backend evidence for " + str(len(evidence)) + " scenarios")


if __name__ == "__main__":
    main()
