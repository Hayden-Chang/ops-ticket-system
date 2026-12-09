"""Bounded synthetic incidents, using the same ingestion, routing and AI task path."""
from datetime import timedelta
from uuid import UUID

from ops.core import event, identifier, operation, require
from ops.models import Alert, InjectionRequest

SOURCE = "ops-injection"
SCENARIOS = {
    "P0": {"title": "数据库连接耗尽", "description": "核心请求无法取得连接，数据库拒绝新会话。", "dependency": "database",
           "before": "connection_pool active=32 idle=0 pending=64",
           "error": "DatabasePoolTimeout: acquire connection exceeded 3000ms\n  at PaymentRepository.acquire_connection()\n  at CheckoutHandler.handle()",
           "upstream_error": "connection refused: too many connections; current=32 max_connections=32",
           "after": "connection waits remain high; queued_requests=64",
           "change": "数据库连接上限由 100 调整为 32；应用连接池上限仍为 100。", "duration_ms": 3000},
    "P1": {"title": "缓存认证失败", "description": "客户端凭据版本未同步，缓存访问持续被拒绝。", "dependency": "cache",
           "before": "cache client_credential_version=17 configured_pool=16",
           "error": "CacheAuthenticationError: AUTH failed for credential_version=17\n  at CacheClient.connect()\n  at SessionRepository.load()",
           "upstream_error": "WRONGPASS credential version mismatch; expected_version=18 received_version=17",
           "after": "cache misses rising; authentication_failures=28; fallback=database",
           "change": "缓存服务凭据轮换到版本 18，应用侧凭据仍为版本 17。", "duration_ms": 850},
    "P2": {"title": "上游服务返回 503", "description": "依赖服务没有健康实例，请求重试后仍失败。", "dependency": "upstream",
           "before": "http_client inflight=4 retries=2 timeout_ms=2000",
           "error": "UpstreamUnavailable: HTTP 503 after 2 retries\n  at QuoteClient.fetch()\n  at OrderHandler.calculate()",
           "upstream_error": "no healthy upstream; ready_instances=0 desired_instances=2; readiness probe failed",
           "after": "circuit_breaker state=open; failed_requests=3; other_routes=healthy",
           "change": "上游滚动发布后，两个实例的 readiness 探测均失败。", "duration_ms": 1800},
    "P3": {"title": "备份目录权限异常", "description": "非关键备份任务写入失败，在线请求仍正常。", "dependency": "storage",
           "before": "scheduled_backup running=true online_requests=healthy",
           "error": "PermissionError: EACCES writing /var/backups/daily.json\n  at BackupWriter.save()\n  at BackupJob.run()",
           "upstream_error": "write denied: path=/var/backups directory_mode=0400 owner_uid=0 caller_uid=1001",
           "after": "backup retry scheduled; last_backup_retained=true online_requests=healthy",
           "change": "备份目录权限从 0770 变为 0400，执行任务的 uid 仍为 1001。", "duration_ms": 120},
}


def injection_scope(task):
    """Only generated exercises get a dataset boundary; real incident windows are unchanged."""
    alert = task["input"]["incident"]["alert"]
    if alert["source"] != SOURCE or alert.get("attributes", {}).get("synthetic") is not True:
        return None
    id = alert["source_event_id"]
    if alert["attributes"].get("injection", {}).get("id") != id:
        return None
    try:
        return str(UUID(id))
    except (ValueError, TypeError, AttributeError):
        return None


def make_bundle(value, injection_id, now, actor):
    priority, service, environment = value["priority"], value["service"], value["environment"]
    scenario = SCENARIOS[priority]
    trace = "inject-" + injection_id
    # Distinct stream instances prevent nearby scenarios from becoming each other's context.
    edge, dependency = "exercise-edge", "exercise-" + scenario["dependency"]
    base = now - timedelta(seconds=5)
    logs = []

    def log(component, name, position, level, text, request=trace):
        logs.append({"source": SOURCE, "record_id": f"{injection_id}:{component}:{position}", "service": name,
                     "environment": environment, "instance": f"inject-{injection_id}-{component}", "stream": "application.log",
                     "position": position, "occurred_at": (base + timedelta(milliseconds=position * 100)).isoformat(),
                     "level": level, "text": text, "trace_id": request, "span_id": component if request == trace else None})

    log("edge", edge, 0, "INFO", f"request received target={service} synthetic=true")
    log("edge", edge, 35, "ERROR", f"downstream request failed target={service} trace={trace}")
    log("handler", service, 0, "INFO", scenario["before"], None)
    log("handler", service, 1, "INFO", f"handler started trace={trace} dependency={dependency}")
    log("handler", service, 2, "INFO", f"dependency call started target={dependency}")
    log("handler", service, 32, "ERROR", scenario["error"])
    log("handler", service, 33, "WARN", scenario["after"], trace + "-other")
    log("handler", service, 34, "INFO", "request ended outcome=failed; error recorded for investigation")
    log("handler", service, 36, "INFO", "next observation: " + scenario["after"], None)
    log("dependency", dependency, 0, "INFO", "configuration active: " + scenario["change"], None)
    log("dependency", dependency, 2, "INFO", f"dependency request received caller={service}")
    log("dependency", dependency, 31, "ERROR", scenario["upstream_error"])
    log("dependency", dependency, 34, "WARN", "dependency remains degraded; investigation required", None)
    spans = [{"trace_id": trace, "span_id": span, "parent_span_id": parent, "service": name,
              "environment": environment, "name": operation_name, "started_at": base.isoformat(),
              "ended_at": (base + timedelta(milliseconds=3500 if span == "edge" else 3300 if span == "handler" else 3200)).isoformat(),
              "status": "ERROR"}
             for span, parent, name, operation_name in (
                 ("edge", None, edge, "POST /exercise/request"),
                 ("handler", "edge", service, "handle request / scheduled job"),
                 ("dependency", "handler", dependency, "dependency operation"))]
    changes = [{"id": "inject-" + injection_id, "service": dependency, "environment": environment,
                "occurred_at": (now - timedelta(minutes=2)).isoformat(), "description": "[演练注入] " + scenario["change"]}]
    metadata = {"id": injection_id, "priority": priority, "title": scenario["title"], "actor": actor,
                "trace_id": trace, "counts": {"logs": len(logs), "spans": len(spans), "changes": len(changes)}}
    alert = Alert.model_validate({"source": SOURCE, "source_event_id": injection_id, "fingerprint": trace,
        "service": service, "environment": environment, "severity": priority, "impact": "widespread" if priority == "P0" else "limited",
        "summary": f"[演练 {priority}] {scenario['title']}", "occurred_at": now.isoformat(), "trace_ids": [trace],
        "attributes": {"synthetic": True, "injection": metadata}}).document()
    return {"alert": alert, "logs": logs, "spans": spans, "changes": changes}


class InjectionMixin:
    def injection_options(self, tenant):
        with self.db.transaction() as conn:
            catalog = self.catalog(conn, tenant)
            return {"scenarios": [{"priority": priority, "title": item["title"], "description": item["description"]}
                                   for priority, item in SCENARIOS.items()],
                    "services": [{"id": id, "name": row["body"]["name"]} for id, row in catalog.get("services", {}).items() if row["body"]["active"]],
                    "environments": sorted({row["body"]["environment"] for row in catalog.get("oncall", {}).values()}) or ["production"]}

    def inject_incident(self, tenant, value, actor, key):
        value = InjectionRequest.model_validate(value).document()
        with self.db.transaction() as conn:
            def inject():
                service = self.catalog(conn, tenant).get("services", {}).get(value["service"], {}).get("body", {})
                require(service.get("active"), "INVALID_REFERENCE", "Select an active registered service", 422)
                now, injection_id = self.now(), identifier()
                bundle = make_bundle(value, injection_id, now, actor)
                for kind in ("logs", "spans", "changes"):
                    self.ingest_observability_in(conn, tenant, kind, bundle[kind])
                # One transaction: no worker can see the task before all source data exists.
                result = self.ingest_in(conn, tenant, bundle["alert"], now)
                incident = result["incident"]
                metadata = bundle["alert"]["attributes"]["injection"]
                event(conn, tenant, incident["id"], "incident.injected", metadata, actor)
                tasks = conn.execute("SELECT id,kind,revision,status FROM ai_tasks WHERE tenant=%s AND incident_id=%s ORDER BY created_at,id",
                                     (tenant, incident["id"])).fetchall()
                return {"id": injection_id, "incident": incident, "injection": metadata, "tasks": tasks}
            return operation(conn, tenant, key, {"action": "inject_incident", "value": value, "actor": actor}, inject)

    def list_injections(self, tenant):
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT i.*,a.source_event_id AS injection_id,a.body->'attributes'->'injection' AS injection_metadata "
                "FROM alerts a JOIN incidents i ON i.tenant=a.tenant AND i.id=a.incident_id "
                "WHERE a.tenant=%s AND a.source=%s AND a.body->'attributes'->>'synthetic'='true' "
                "ORDER BY a.received_at DESC,a.source_event_id DESC LIMIT 20", (tenant, SOURCE)).fetchall()
            tasks = conn.execute("SELECT id,incident_id,kind,revision,status FROM ai_tasks WHERE tenant=%s AND incident_id=ANY(%s) ORDER BY created_at,id",
                                 (tenant, [row["id"] for row in rows])).fetchall() if rows else []
            items = []
            for row in rows:
                id, metadata = row.pop("injection_id"), row.pop("injection_metadata")
                items.append({"id": id, "injection": metadata, "incident": row,
                              "tasks": [task for task in tasks if task["incident_id"] == row["id"]]})
            return {"items": items}

    def injection_data(self, tenant, id):
        with self.db.transaction() as conn:
            row = conn.execute("SELECT body FROM alerts WHERE tenant=%s AND source=%s AND source_event_id=%s", (tenant, SOURCE, id)).fetchone()
            require(row and row["body"]["attributes"].get("synthetic"), "NOT_FOUND", "Injection not found", 404)
            # Exact instance identities include background logs with no trace ID.
            instances = [f"inject-{id}-{component}" for component in ("edge", "handler", "dependency")]
            trace = row["body"]["trace_ids"][0]
            return {"logs": conn.execute("SELECT * FROM log_records WHERE tenant=%s AND source=%s AND instance=ANY(%s) ORDER BY service,position", (tenant, SOURCE, instances)).fetchall(),
                    "spans": [item["body"] for item in conn.execute("SELECT body FROM trace_spans WHERE tenant=%s AND environment=%s AND trace_id=%s ORDER BY started_at,span_id", (tenant, row["body"]["environment"], trace))],
                    "changes": [item["body"] for item in conn.execute("SELECT body FROM changes WHERE tenant=%s AND id=%s", (tenant, "inject-" + id))]}
