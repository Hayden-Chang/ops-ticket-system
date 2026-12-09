import asyncio
import json
import os
from contextlib import asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from ops import models
from ops.auth import Auth, Principal, request_key
from ops.core import OpsError, require
from ops.db import Database
from ops.service import OpsService


class Preview(models.Model):
    policy: models.Policy
    alerts: list[models.Alert] = Field(max_length=100)
    at: models.AwareDatetime


class ObservationBatch(models.Model):
    records: list[dict] = Field(min_length=1, max_length=100)


class ToolCall(models.RunIdentity):
    call_id: models.ID
    arguments: dict


def create_app(service=None, auth=None, migrate=None):
    @asynccontextmanager
    async def lifespan(app):
        if app.state.service is None:
            app.state.service = OpsService(Database(connections=int(os.getenv("OPS_DB_CONNECTIONS", "12"))))
        if app.state.auth is None:
            app.state.auth = Auth()
        if migrate if migrate is not None else os.getenv("OPS_MIGRATE") == "1":
            await run_in_threadpool(app.state.service.db.initialize)
        yield

    app = FastAPI(title="Operations Tickets", version="1.0", lifespan=lifespan)
    app.state.service, app.state.auth = service, auth

    @app.middleware("http")
    async def process_boundary(request, call_next):
        mode = os.getenv("OPS_API_MODE", "all")
        internal = request.url.path.startswith("/internal/")
        if (mode == "public" and internal) or (mode == "worker" and not internal and request.url.path != "/api/ops/health"):
            return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Route unavailable in this process"}}, 404)
        return await call_next(request)

    def svc(request: Request):
        return request.app.state.service

    def principal(request: Request):
        return request.app.state.auth.user(request.headers.get("authorization", ""))

    def worker(request: Request):
        request.app.state.auth.worker(request.headers.get("authorization", ""))

    User = Annotated[Principal, Depends(principal)]
    Service = Annotated[OpsService, Depends(svc)]
    Key = Annotated[str, Depends(request_key)]

    @app.exception_handler(OpsError)
    async def domain_error(request, error):
        return JSONResponse({"code": error.code, "detail": error.message}, status_code=error.status)

    @app.exception_handler(ValidationError)
    async def validation_error(request, error):
        return JSONResponse({"code": "VALIDATION_ERROR", "detail": jsonable_encoder(error.errors(), custom_encoder={ValueError: str})}, 422)

    @app.exception_handler(psycopg.Error)
    async def database_error(request, error):
        conflict = isinstance(error, psycopg.IntegrityError)
        return JSONResponse({"code": "CONSTRAINT_CONFLICT" if conflict else "DATABASE_UNAVAILABLE",
                             "detail": "Database constraint conflict" if conflict else "Database operation unavailable; retry with the same request key"},
                            409 if conflict else 503)

    @app.middleware("http")
    async def body_limit(request, call_next):
        # Enforce a real streamed-body limit, not just an untrusted Content-Length.
        if request.method in ("POST", "PUT", "PATCH"):
            data = bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > 2_000_000:
                    return JSONResponse({"code": "PAYLOAD_TOO_LARGE"}, 413)
            request._body = bytes(data)
        return await call_next(request)

    @app.get("/api/ops/health")
    def health(service: Service):
        return {"ready": service.db.healthy(), "ai_required": False}

    @app.get("/api/ops/me")
    def me(user: User):
        return {"tenant": user.tenant, "actor": user.actor, "roles": sorted(user.roles)}

    @app.get("/api/ops/catalog/{kind}")
    def list_catalog(kind: str, user: User, service: Service, after: str = "", limit: int = Query(100, ge=1, le=200)):
        user.allow("dispatcher", "responder", "viewer")
        return service.list_catalog(user.tenant, kind, after, limit)

    @app.put("/api/ops/catalog/{kind}/{id}")
    def save_catalog(kind: str, id: models.ID, body: models.CatalogWrite, user: User, service: Service, key: Key):
        user.allow("admin")
        return service.save_catalog(user.tenant, kind, id, body.value, body.expected_version, user.actor, key)

    @app.get("/api/ops/settings")
    def get_settings(user: User, service: Service):
        user.allow("dispatcher")
        with service.db.transaction() as conn:
            return service.settings(conn, user.tenant)

    @app.put("/api/ops/settings")
    def save_settings(body: models.CatalogWrite, user: User, service: Service, key: Key):
        user.allow("admin")
        return service.save_settings(user.tenant, body.value, body.expected_version, user.actor, key)

    @app.get("/api/ops/catalog/{kind}/{id}/history")
    def catalog_history(kind: str, id: str, user: User, service: Service, after: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
        user.allow("dispatcher")
        with service.db.transaction() as conn:
            return {"items": conn.execute("SELECT * FROM catalog_history WHERE tenant=%s AND kind=%s AND id=%s AND version>%s ORDER BY version LIMIT %s",
                                          (user.tenant, kind, id, after, limit)).fetchall()}

    @app.post("/api/ops/policies/preview")
    def preview(body: Preview, user: User, service: Service):
        user.allow("dispatcher")
        return service.preview_policy(user.tenant, body.policy.document(), [a.document() for a in body.alerts], body.at)

    @app.post("/api/ops/alerts")
    def alerts(body: models.Alert, user: User, service: Service):
        user.allow("alert", "dispatcher")
        return service.ingest(user.tenant, body.document())

    @app.get("/api/ops/injection-options")
    def injection_options(user: User, service: Service):
        user.allow("dispatcher")
        return service.injection_options(user.tenant)

    @app.post("/api/ops/injections")
    def inject(body: models.InjectionRequest, user: User, service: Service, key: Key):
        user.allow("dispatcher")
        return service.inject_incident(user.tenant, body.document(), user.actor, key)

    @app.get("/api/ops/injections")
    def injections(user: User, service: Service):
        user.allow("dispatcher")
        return service.list_injections(user.tenant)

    @app.get("/api/ops/injections/{id}")
    def injection_data(id: models.ID, user: User, service: Service):
        user.allow("dispatcher")
        return service.injection_data(user.tenant, id)

    @app.get("/api/ops/incidents")
    def incidents(user: User, service: Service, priority: models.Priority | None = None, status: str | None = None,
                  operator: str | None = None, after: str = "", limit: int = Query(50, ge=1, le=200)):
        user.allow("dispatcher", "responder", "viewer")
        return service.list_incidents(user.tenant, priority, status, operator, after, limit)

    @app.get("/api/ops/incidents/{id}")
    def incident(id: str, user: User, service: Service):
        user.allow("dispatcher", "responder", "viewer")
        return service.get_incident(user.tenant, id)

    @app.get("/api/ops/incidents/{id}/events")
    def incident_events(id: str, user: User, service: Service, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)):
        user.allow("dispatcher", "responder", "viewer")
        with service.db.transaction() as conn:
            service.incident(conn, user.tenant, id)
            rows = conn.execute("SELECT * FROM incident_events WHERE tenant=%s AND incident_id=%s AND seq>%s ORDER BY seq LIMIT %s",
                                (user.tenant, id, after, limit)).fetchall()
            return {"items": rows, "next": rows[-1]["seq"] if rows else after}

    @app.post("/api/ops/incidents/{id}/acknowledge")
    def acknowledge(id: str, body: models.VersionAction, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.acknowledge(user.tenant, id, user.actor, body.expected_version, key, user.dispatcher)

    @app.post("/api/ops/incidents/{id}/assignment")
    def assign(id: str, body: models.AssignmentAction, user: User, service: Service, key: Key):
        user.allow("dispatcher")
        return service.assign(user.tenant, id, body.document(), user.actor, key, user.dispatcher)

    @app.post("/api/ops/incidents/{id}/claim-escalation")
    def claim_escalation(id: str, body: models.EscalationClaim, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.claim_escalation(user.tenant, id, user.actor, body.document(), key)

    @app.post("/api/ops/incidents/{id}/handoffs")
    def handoff(id: str, body: models.AssignmentAction, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.handoff(user.tenant, id, body.document(), user.actor, key, user.dispatcher)

    @app.post("/api/ops/handoffs/{id}/accept")
    def accept_handoff(id: str, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.accept_handoff(user.tenant, id, user.actor, key)

    @app.post("/api/ops/incidents/{id}/transition")
    def transition(id: str, body: models.Transition, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.transition(user.tenant, id, body.document(), user.actor, key, user.dispatcher)

    @app.post("/api/ops/incidents/{id}/priority")
    def priority(id: str, body: models.PriorityAction, user: User, service: Service, key: Key):
        user.allow("dispatcher")
        return service.set_priority(user.tenant, id, body.document(), user.actor, key)

    @app.post("/api/ops/incidents/{id}/collaborators")
    def collaborators(id: str, body: models.Collaborators, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.collaborators(user.tenant, id, body.document(), user.actor, key, user.dispatcher)

    @app.post("/api/ops/incidents/{id}/ai-tasks")
    def create_task(id: str, body: models.TaskRequest, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.create_task(user.tenant, id, body.kind, body.revision, user.actor, key, user.dispatcher)

    @app.get("/api/ops/ai-tasks/{id}")
    def task(id: str, user: User, service: Service):
        user.allow("responder", "dispatcher")
        return service.get_task(user.tenant, id)

    @app.post("/api/ops/ai-tasks/{id}/{action}")
    def task_control(id: str, action: str, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        require(action in ("resume", "cancel"), "NOT_FOUND", "Unknown task action", 404)
        return service.task_control(user.tenant, id, action, user.actor, key, user.dispatcher)

    @app.get("/api/ops/ai-tasks/{id}/events")
    def task_events(id: str, user: User, service: Service, after: int = Query(-1, ge=-1), limit: int = Query(100, ge=1, le=200)):
        user.allow("responder", "dispatcher")
        return service.task_events(user.tenant, id, after, limit)

    @app.get("/api/ops/ai-tasks/{id}/stream")
    async def task_stream(id: str, request: Request, user: User, service: Service, after: int = Query(-1, ge=-1)):
        user.allow("responder", "dispatcher")
        last_id = request.headers.get("last-event-id")
        if last_id is not None:
            require(last_id.isdigit() and len(last_id) <= 18, "INVALID_CURSOR", "Last-Event-ID must be a nonnegative sequence", 422)
            after = max(after, int(last_id))
        await run_in_threadpool(service.get_task, user.tenant, id)

        async def stream():
            cursor = after
            while not await request.is_disconnected():
                page = await run_in_threadpool(service.task_events, user.tenant, id, cursor, 100)
                for item in page["items"]:
                    cursor = item["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(jsonable_encoder(item), ensure_ascii=False)}\n\n"
                task = await run_in_threadpool(service.get_task, user.tenant, id)
                if task["status"] in ("succeeded", "insufficient_evidence", "failed", "cancelled") and len(page["items"]) < 100:
                    yield f"event: status\ndata: {json.dumps({'status': task['status']})}\n\n"
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/ops/reports/{id}")
    def report(id: str, user: User, service: Service):
        user.allow("responder", "dispatcher")
        return service.get_report(user.tenant, id)

    @app.post("/api/ops/reports/{id}/reviews")
    def review(id: str, body: models.Review, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.review_report(user.tenant, id, body.document(), user.actor, key, user.dispatcher)

    @app.post("/api/ops/incidents/{id}/conclusions")
    def conclusion(id: str, body: models.Conclusion, user: User, service: Service, key: Key):
        user.allow("responder", "dispatcher")
        return service.write_conclusion(user.tenant, id, body.document(), user.actor, key, user.dispatcher)

    @app.get("/api/ops/evidence/{id}")
    def evidence(id: str, user: User, service: Service):
        user.allow("responder", "dispatcher")
        return service.get_evidence(user.tenant, id)

    @app.post("/api/ops/observability/{kind}")
    def observations(kind: str, body: ObservationBatch, user: User, service: Service):
        user.allow("observability")
        return service.ingest_observability(user.tenant, kind, body.records)

    @app.get("/api/ops/proposals/{id}")
    def proposal(id: str, user: User, service: Service):
        user.allow("responder", "dispatcher")
        with service.db.transaction() as conn:
            row = conn.execute("SELECT * FROM routing_proposals WHERE tenant=%s AND id=%s", (user.tenant, id)).fetchone()
            require(row, "NOT_FOUND", "Proposal not found", 404)
            return row

    @app.get("/api/ops/metrics")
    def metrics(user: User, service: Service):
        user.allow("dispatcher")
        with service.db.transaction() as conn:
            return {
                "incidents": conn.execute(
                    "SELECT priority,status,count(*) AS count,avg(extract(epoch FROM (assigned_at-opened_at))) AS assignment_seconds, "
                    "percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM (assigned_at-opened_at))) AS assignment_p95_seconds, "
                    "percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM (acknowledged_at-opened_at))) AS acknowledgement_p95_seconds "
                    "FROM incidents WHERE tenant=%s GROUP BY priority,status", (user.tenant,),
                ).fetchall(),
                "ai_tasks": conn.execute("SELECT kind,status,count(*) AS count FROM ai_tasks WHERE tenant=%s GROUP BY kind,status", (user.tenant,)).fetchall(),
                "notifications": conn.execute("SELECT priority,status,count(*) AS count FROM notification_jobs WHERE tenant=%s GROUP BY priority,status", (user.tenant,)).fetchall(),
            }

    # Internal routes accept a worker credential; tenant is read from the durable task, never a model parameter.
    @app.post("/internal/ops/tasks/claim", dependencies=[Depends(worker)])
    def claim(body: models.Claim, service: Service):
        return {"task": service.claim_task(body.worker_id, body.kind)}

    def task_tenant(service, id):
        with service.db.transaction() as conn:
            row = conn.execute("SELECT tenant FROM ai_tasks WHERE id=%s", (id,)).fetchone()
            require(row, "NOT_FOUND", "Task not found", 404)
            return row["tenant"]

    @app.get("/internal/ops/tasks/{id}", dependencies=[Depends(worker)])
    def worker_task(id: str, service: Service):
        return service.get_task(task_tenant(service, id), id)

    @app.post("/internal/ops/tasks/{id}/heartbeat", dependencies=[Depends(worker)])
    def heartbeat(id: str, body: models.RunIdentity, service: Service):
        return service.heartbeat(task_tenant(service, id), id, body.worker_id, body.run_epoch)

    @app.post("/internal/ops/tasks/{id}/sending", dependencies=[Depends(worker)])
    def sending(id: str, body: models.RunIdentity, service: Service):
        return service.mark_sending(task_tenant(service, id), id, body.worker_id, body.run_epoch)

    @app.post("/internal/ops/tasks/{id}/state", dependencies=[Depends(worker)])
    def state(id: str, body: models.RunUpdate, service: Service):
        return service.update_run(task_tenant(service, id), id, body.worker_id, body.run_epoch, body.state, body.message_id, body.error)

    @app.post("/internal/ops/tasks/{id}/events", dependencies=[Depends(worker)])
    def runtime_event(id: str, body: models.TaskEvent, service: Service):
        return service.append_task_event(task_tenant(service, id), id, body.worker_id, body.run_epoch, body.seq, body.kind, body.data)

    @app.post("/internal/ops/tasks/{id}/tools/{name}", dependencies=[Depends(worker)])
    def tool(id: str, name: str, body: ToolCall, service: Service):
        return service.execute_tool(task_tenant(service, id), id, body.worker_id, body.run_epoch, name, body.arguments, body.call_id)

    return app


app = create_app()
