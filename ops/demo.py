"""Seed a dedicated empty demo tenant through public APIs, then create one P0 incident."""
import argparse
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx


def seed(client, now=None):
    now = now or datetime.now(timezone.utc)
    existing = client.get("/api/ops/catalog/teams")
    existing.raise_for_status()
    if existing.json()["items"]:
        raise ValueError("Demo seeding requires an empty tenant; existing organization will not be changed")
    def write(path, value):
        response = client.put(path, headers={"Idempotency-Key": str(uuid4())}, json={"expected_version": 0, "value": value})
        response.raise_for_status()
        return response.json()
    write("/api/ops/catalog/teams/payment", {"name": "支付平台组", "description": "支付接口与渠道接入的运维"})
    write("/api/ops/catalog/operators/oncall", {"name": "支付值班员", "team_id": "payment", "description": "支付接口和连接池维护"})
    write("/api/ops/catalog/services/pay-api", {"name": "支付 API", "owner_team_id": "payment", "tier": "core"})
    write("/api/ops/catalog/oncall/payment", {"team_id": "payment", "environment": "production", "primary": "oncall",
          "starts_at": (now-timedelta(days=1)).isoformat(), "ends_at": (now+timedelta(days=7)).isoformat()})
    write("/api/ops/settings", {"fallback_team_id": "payment", "emergency_operator_ids": ["oncall"]})
    logs = [{"source": "demo", "record_id": "demo-" + str(i), "service": "pay-api", "environment": "production",
             "instance": "pay-01", "stream": "app.log", "position": i, "occurred_at": now.isoformat(),
             "level": "ERROR" if i == 101 else "INFO", "trace_id": "demo-trace", "span_id": "pay-span", "text": text}
            for i, text in ((100, "pool active=100 idle=0"), (101, "database connection timeout\n  at acquire_connection()"), (102, "pending requests=45"))]
    response = client.post("/api/ops/observability/logs", json={"records": logs})
    response.raise_for_status()
    response = client.post("/api/ops/alerts", json={"source": "demo", "source_event_id": "demo-p0", "fingerprint": "demo-payment-failure",
                           "service": "pay-api", "environment": "production", "severity": "critical", "impact": "widespread",
                           "summary": "支付服务大量失败", "occurred_at": now.isoformat(), "trace_ids": ["demo-trace"]})
    response.raise_for_status()
    return response.json()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8110")
    args = parser.parse_args()
    with httpx.Client(base_url=args.url, headers={"Authorization": "Bearer " + os.environ["OPS_DEMO_TOKEN"]}, timeout=10) as client:
        incident = seed(client)["incident"]
        print({"incident_id": incident["id"], "priority": incident["priority"], "operator": incident["primary_operator_id"],
               "details": args.url + "/api/ops/incidents/" + incident["id"]})
