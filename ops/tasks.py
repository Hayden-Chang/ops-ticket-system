from datetime import datetime, timedelta

from ops.core import digest, event, identifier, jb, operation, require, serial
from ops.models import AnalysisReport, RoutingProposal
from ops.rules import eligible, oncall_candidates

ACTIVE = ("queued", "starting", "running", "recovering")
TERMINAL = ("succeeded", "insufficient_evidence", "failed", "cancelled")


class TaskMixin:
    def create_task_in(self, conn, incident, kind, revision):
        existing = conn.execute(
            "SELECT * FROM ai_tasks WHERE tenant=%s AND incident_id=%s AND kind=%s AND revision=%s",
            (incident["tenant"], incident["id"], kind, revision),
        ).fetchone()
        if existing:
            return existing
        last = conn.execute("SELECT COALESCE(max(revision),0) AS revision FROM ai_tasks WHERE tenant=%s AND incident_id=%s AND kind=%s",
                            (incident["tenant"], incident["id"], kind)).fetchone()["revision"]
        require(revision == last + 1, "INVALID_REVISION", "New analysis must use the next explicit revision", 422)
        require(incident["status"] in ("open", "in_progress"), "INVALID_STATE", "Incident is not active")
        settings = incident["policy_snapshot"]
        alerts = [row["body"] for row in conn.execute(
            "SELECT body FROM alerts WHERE tenant=%s AND incident_id=%s ORDER BY received_at DESC LIMIT 50",
            (incident["tenant"], incident["id"]),
        )] or [incident["alert"]]
        times = [datetime.fromisoformat(a["occurred_at"]) for a in alerts]
        seconds = settings["analysis_window_seconds"]
        input = {
            "incident": serial(incident), "alerts": alerts,
            "window_start": (min(times) - timedelta(seconds=seconds)).isoformat(),
            "window_end": (max(times) + timedelta(seconds=seconds)).isoformat(),
            "trace_ids": sorted({id for a in alerts for id in a.get("trace_ids", [])}),
            "assignment_version": incident["assignment_version"], "data_cutoff": self.now().isoformat(),
        }
        budget = {key: settings["ai_" + key] for key in ("max_seconds", "max_steps", "max_tokens", "max_queries")}
        id = identifier()
        task = conn.execute(
            "INSERT INTO ai_tasks(id,tenant,incident_id,kind,revision,session_id,request_id,input,budget,created_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (id, incident["tenant"], incident["id"], kind, revision, "ops-" + identifier(), identifier(), jb(input), jb(budget), self.now()),
        ).fetchone()
        event(conn, incident["tenant"], incident["id"], "ai.task_created", {"task_id": id, "kind": kind, "revision": revision})
        return task

    def create_task(self, tenant, incident_id, kind, revision, actor, key, admin=False):
        with self.db.transaction() as conn:
            def create():
                incident = self.incident(conn, tenant, incident_id, True)
                self.check_handler(incident, actor, admin)
                return self.create_task_in(conn, incident, kind, revision)
            return operation(conn, tenant, key, {"action": "task", "incident": incident_id, "kind": kind, "revision": revision}, create)

    def task(self, conn, tenant, id, lock=False):
        row = conn.execute("SELECT * FROM ai_tasks WHERE tenant=%s AND id=%s" + (" FOR UPDATE" if lock else ""),
                           (tenant, id)).fetchone()
        require(row, "NOT_FOUND", "AI task not found", 404)
        return row

    def get_task(self, tenant, id):
        with self.db.transaction() as conn:
            task = self.task(conn, tenant, id)
            last = conn.execute("SELECT seq,kind,body,created_at FROM ai_events WHERE task_id=%s ORDER BY seq DESC LIMIT 1", (id,)).fetchone()
            call = conn.execute("SELECT body->>'name' AS name FROM ai_events WHERE task_id=%s AND kind='tool/call' ORDER BY seq DESC LIMIT 1", (id,)).fetchone()
            name = call["name"] if call else None
            stage = ("collecting_logs" if name in ("get_trace", "search_logs", "read_log_context", "read_evidence_snapshot")
                     else "retrieving_context" if name in ("get_incident", "get_recent_changes", "search_incident_cases", "search_responsibilities", "get_oncall", "get_service_ownership")
                     else "publishing" if name in ("submit_analysis_report", "submit_routing_proposal") else task["status"])
            task["progress"] = {"stage": task["status"] if task["status"] in TERMINAL else stage,
                                "steps": task["step_count"], "last_event_seq": last["seq"] if last else -1,
                                "updated_at": last["created_at"] if last else task["heartbeat_at"],
                                "elapsed_seconds": max(0, ((task["finished_at"] or self.now()) - task["started_at"]).total_seconds()) if task["started_at"] else 0}
            return task

    def claim_task(self, worker, kind=None):
        with self.db.transaction() as conn:
            return conn.execute(
                "WITH candidate AS (SELECT id FROM ai_tasks WHERE status IN ('queued','recovering') "
                "AND owner IS NULL AND cancel_requested=false AND (%s::text IS NULL OR kind=%s) "
                "ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1) "
                "UPDATE ai_tasks t SET owner=%s,run_epoch=run_epoch+1,heartbeat_at=%s,status='starting',"
                "started_at=COALESCE(started_at,%s) FROM candidate c WHERE t.id=c.id RETURNING t.*",
                (kind, kind, worker, self.now(), self.now()),
            ).fetchone()

    def assert_run(self, conn, tenant, id, worker, epoch, active=True):
        task = self.task(conn, tenant, id, True)
        require(task["owner"] == worker and task["run_epoch"] == epoch, "STALE_EXECUTION", "Execution ownership changed")
        if active:
            require(task["status"] in ("starting", "running", "recovering"), "TASK_NOT_RUNNING", "Task is not executing")
            require(not task["cancel_requested"], "CANCELLED", "Cancellation requested")
            require(not self.over_budget(task), "BUDGET_EXHAUSTED", "AI execution budget exhausted")
        return task

    def over_budget(self, task):
        return bool(
            (task["started_at"] and (self.now() - task["started_at"]).total_seconds() >= task["budget"]["max_seconds"])
            or task["step_count"] > task["budget"]["max_steps"]
            or task["token_count"] >= task["budget"]["max_tokens"]
        )

    def heartbeat(self, tenant, id, worker, epoch):
        with self.db.transaction() as conn:
            task = self.assert_run(conn, tenant, id, worker, epoch, False)
            stop = task["cancel_requested"] or task["status"] in TERMINAL or self.over_budget(task)
            conn.execute("UPDATE ai_tasks SET heartbeat_at=%s WHERE id=%s", (self.now(), id))
            return {"stop": bool(stop), "status": task["status"], "budget_exhausted": self.over_budget(task)}

    def update_run(self, tenant, id, worker, epoch, state, message_id=None, error=None):
        with self.db.transaction() as conn:
            original = self.task(conn, tenant, id)
            self.incident(conn, tenant, original["incident_id"], True)
            task = self.assert_run(conn, tenant, id, worker, epoch, False)
            if task["status"] in TERMINAL:
                return task
            if task["cancel_requested"]:
                state = "cancelled"
            delivery = "delivery_unknown" if state == "delivery_unknown" else ("accepted_observed" if message_id else task["delivery_state"])
            status = "failed" if state == "delivery_unknown" else state
            require(status in ("running", "failed", "cancelled"), "INVALID_STATE", "Invalid execution transition", 422)
            conn.execute(
                "UPDATE ai_tasks SET status=%s,delivery_state=%s,message_id=COALESCE(%s,message_id),last_error=%s,"
                "heartbeat_at=%s,finished_at=%s WHERE id=%s",
                (status, delivery, message_id, error, self.now(), self.now() if status in TERMINAL else None, id),
            )
            event(conn, tenant, task["incident_id"], "ai.task_changed", {"task_id": id, "status": status, "error": error})
            return self.task(conn, tenant, id)

    def mark_sending(self, tenant, id, worker, epoch):
        with self.db.transaction() as conn:
            task = self.assert_run(conn, tenant, id, worker, epoch)
            require(task["delivery_state"] == "prepared", "DELIVERY_UNKNOWN", "Reconcile durable history before sending another prompt")
            conn.execute("UPDATE ai_tasks SET delivery_state='sending' WHERE id=%s", (id,))
            return self.task(conn, tenant, id)

    def task_control(self, tenant, id, action, actor, key, admin=False):
        with self.db.transaction() as conn:
            def control():
                original = self.task(conn, tenant, id)
                incident = self.incident(conn, tenant, original["incident_id"], True)
                self.check_handler(incident, actor, admin)
                task = self.task(conn, tenant, id, True)
                if action == "cancel":
                    if task["status"] not in TERMINAL:
                        conn.execute(
                            "UPDATE ai_tasks SET cancel_requested=true,status=CASE WHEN status IN ('queued','recovering') THEN 'cancelled' ELSE status END "
                            "WHERE id=%s", (id,),
                        )
                else:
                    require(incident["status"] in ("open", "in_progress"), "INVALID_STATE", "Incident is not active")
                    require(task["status"] not in ("succeeded", "insufficient_evidence", "cancelled"), "INVALID_STATE", "Use a new revision for a finished task")
                    fresh = task["heartbeat_at"] and task["heartbeat_at"] > self.now() - timedelta(seconds=60)
                    require(task["status"] == "failed" or (task["status"] in ("starting", "running") and not fresh),
                            "ALREADY_RUNNING", "Existing task is active or already queued")
                    require(not self.over_budget(task), "BUDGET_EXHAUSTED", "Resume does not reset the original budget; create an explicit new revision")
                    conn.execute("UPDATE ai_tasks SET status='recovering',owner=NULL,finished_at=NULL,last_error=NULL WHERE id=%s", (id,))
                event(conn, tenant, incident["id"], "ai." + action + "_requested", {"task_id": id}, actor)
                return self.task(conn, tenant, id)
            return operation(conn, tenant, key, {"action": action, "task_id": id, "actor": actor}, control)

    def append_task_event(self, tenant, id, worker, epoch, seq, kind, data):
        require(len(str(data)) <= 256000, "PAYLOAD_TOO_LARGE", "Projection event exceeds limit", 422)
        with self.db.transaction() as conn:
            task = self.assert_run(conn, tenant, id, worker, epoch, False)
            old = conn.execute("SELECT kind,body FROM ai_events WHERE task_id=%s AND seq=%s", (id, seq)).fetchone()
            if old:
                require(old["kind"] == kind and digest(old["body"]) == digest(data), "EVENT_CONFLICT", "Sequence already has different content")
                return {"duplicate": True}
            conn.execute("INSERT INTO ai_events(task_id,seq,kind,body) VALUES (%s,%s,%s,%s)", (id, seq, kind, jb(data)))
            # Only trusted runtime events may update counters, never model text.
            step = 1 if kind == "step/start" else 0
            usage = data.get("total_tokens", 0) if kind in ("ops/usage", "assistant/message") else 0
            require(type(usage) is int and usage >= 0, "INVALID_USAGE", "Invalid usage event", 422)
            conn.execute("UPDATE ai_tasks SET step_count=step_count+%s,token_count=token_count+%s,heartbeat_at=%s WHERE id=%s",
                         (step, usage, self.now(), id))
            return {"duplicate": False}

    def task_events(self, tenant, id, after=-1, limit=100):
        with self.db.transaction() as conn:
            self.task(conn, tenant, id)
            rows = conn.execute("SELECT * FROM ai_events WHERE task_id=%s AND seq>%s ORDER BY seq LIMIT %s",
                                (id, after, limit)).fetchall()
            return {"items": rows, "next": rows[-1]["seq"] if rows else after}

    def result_scope(self, conn, tenant, task_id, worker, epoch, kind):
        task = self.task(conn, tenant, task_id)
        incident = self.incident(conn, tenant, task["incident_id"], True)
        task = self.assert_run(conn, tenant, task_id, worker, epoch)
        require(task["kind"] == kind, "TOOL_FORBIDDEN", "Wrong task tool set", 403)
        require(incident["status"] in ("open", "in_progress"), "INCIDENT_CLOSED", "Incident is no longer active")
        return task, incident

    def finish_in(self, conn, task, result_id, status):
        conn.execute("UPDATE ai_tasks SET status=%s,result_id=%s,finished_at=%s,delivery_state='terminal' WHERE id=%s",
                     (status, result_id, self.now(), task["id"]))
        event(conn, task["tenant"], task["incident_id"], "ai.task_changed",
              {"task_id": task["id"], "status": status, "result_id": result_id})

    def submit_report(self, tenant, task_id, worker, epoch, body):
        body = AnalysisReport.model_validate(body).document()
        with self.db.transaction() as conn:
            def submit():
                task, incident = self.result_scope(conn, tenant, task_id, worker, epoch, "rca")
                evidence_ids = {id for hypothesis in body["hypotheses"] for id in hypothesis["evidence_ids"]}
                if evidence_ids:
                    rows = conn.execute(
                        "SELECT l.* FROM evidence_lines l JOIN evidence_snapshots s ON s.id=l.snapshot_id "
                        "WHERE s.task_id=%s AND l.id=ANY(%s)", (task_id, list(evidence_ids)),
                    ).fetchall()
                    require({row["id"] for row in rows} == evidence_ids, "EVIDENCE_INVALID", "Every root cause must cite this task's actual log lines", 422)
                    require(all(digest(row["body"]) == row["content_hash"] for row in rows), "EVIDENCE_INVALID", "Evidence content failed integrity validation", 422)
                id = identifier()
                conn.execute("INSERT INTO reports(id,task_id,tenant,incident_id,version,body) VALUES (%s,%s,%s,%s,%s,%s)",
                             (id, task_id, tenant, incident["id"], task["revision"], jb(body)))
                status = "insufficient_evidence" if body["outcome"] == "insufficient_evidence" else "succeeded"
                self.finish_in(conn, task, id, status)
                event(conn, tenant, incident["id"], "analysis.report_published", {"report_id": id, "version": task["revision"]})
                return {"report_id": id, "version": task["revision"], "status": status}
            # The operation identity survives a new worker epoch and unknown tool outcomes.
            return operation(conn, tenant, task_id + ":report", body, submit)

    def submit_proposal(self, tenant, task_id, worker, epoch, body):
        body = RoutingProposal.model_validate(body).document()
        with self.db.transaction() as conn:
            def submit():
                task, incident = self.result_scope(conn, tenant, task_id, worker, epoch, "routing")
                refs = conn.execute("SELECT * FROM retrieval_refs WHERE task_id=%s AND id=ANY(%s)",
                                    (task_id, body["basis_ids"])).fetchall() if body["basis_ids"] else []
                require({row["id"] for row in refs} == set(body["basis_ids"]), "BASIS_INVALID", "Use retrieved responsibility or case references", 422)
                application = {"applied": False, "reason": "abstain"}
                if body["decision"] == "recommend":
                    catalog = self.catalog(conn, tenant)
                    settings = self.settings(conn, tenant)["body"]
                    valid = (eligible(catalog, body["operator_id"], body["team_id"], incident["alert"])
                             and body["operator_id"] in oncall_candidates(catalog, body["team_id"], incident["alert"], self.now()))
                    target_evidence = any(
                        (ref["body"].get("kind") == "teams" and ref["body"].get("id") == body["team_id"])
                        or ref["body"].get("body", {}).get("team_id") == body["team_id"]
                        or ref["body"].get("body", {}).get("resolved_team_id") == body["team_id"] for ref in refs
                    )
                    require(target_evidence, "BASIS_INVALID", "Retrieved basis must refer to the recommended team", 422)
                    if not valid:
                        reason = "candidate_ineligible"
                    elif incident["priority"] == "P0":
                        reason = "p0_suggestion_only"
                    elif incident["acknowledged_at"] or incident["manual_pinned"]:
                        reason = "handoff_required"
                    elif incident["assignment_version"] != task["input"]["assignment_version"]:
                        reason = "assignment_changed"
                    elif not (settings["auto_route_enabled"] and incident["policy_snapshot"]["auto_route_enabled"]
                              and settings["auto_route_evaluation_id"] == incident["policy_snapshot"]["auto_route_evaluation_id"]):
                        reason = "evaluation_gate_disabled"
                    else:
                        self.assign_in(conn, incident, body["team_id"], body["operator_id"], "ai", body["explanation"], "ai:" + task_id)
                        reason = "applied"
                    application = {"applied": reason == "applied", "reason": reason}
                id = identifier()
                conn.execute("INSERT INTO routing_proposals(id,task_id,tenant,incident_id,body,application) VALUES (%s,%s,%s,%s,%s,%s)",
                             (id, task_id, tenant, incident["id"], jb(body), jb(application)))
                self.finish_in(conn, task, id, "succeeded")
                return {"proposal_id": id, **application}
            return operation(conn, tenant, task_id + ":routing", body, submit)
