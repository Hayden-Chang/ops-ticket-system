from datetime import timedelta

from ops.core import digest, event, identifier, jb, operation, require
from ops.models import Alert
from ops.rules import PRIORITIES, classify, eligible, route


class IncidentMixin:
    def incident(self, conn, tenant, id, lock=False):
        row = conn.execute("SELECT * FROM incidents WHERE tenant=%s AND id=%s" + (" FOR UPDATE" if lock else ""),
                           (tenant, id)).fetchone()
        require(row is not None, "NOT_FOUND", "Incident not found", 404)
        return row

    def check_handler(self, incident, actor, admin=False):
        require(admin or incident["primary_operator_id"] == actor, "FORBIDDEN", "Only the responsible operator may change this incident", 403)

    def enqueue_notification(self, conn, incident, key, kind, recipient=None, at=None):
        notice_id = identifier()
        payload = {
            "notification_id": notice_id,
            "incident_id": incident["id"], "priority": incident["priority"], "service": incident["service"],
            "environment": incident["environment"], "summary": incident["summary"],
            "operator_id": recipient, "assignment_version": incident["assignment_version"],
            "opened_at": incident["opened_at"], "kind": kind,
        }
        conn.execute(
            "INSERT INTO notification_jobs(id,tenant,incident_id,operation_key,priority,kind,recipient_id,body,available_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(tenant,operation_key) DO NOTHING",
            (notice_id, incident["tenant"], incident["id"], key, incident["priority"], kind, recipient, jb(payload), at or self.now()),
        )

    def ingest(self, tenant, value):
        alert = Alert.model_validate(value).document()
        require(len(str(alert["attributes"])) <= 32000, "PAYLOAD_TOO_LARGE", "Alert attributes exceed limit", 422)
        now = self.now()
        with self.db.transaction() as conn:
            return self.ingest_in(conn, tenant, alert, now)

    def ingest_in(self, conn, tenant, alert, now):
        source_identity = digest([tenant, alert["source"], alert["source_event_id"]])
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops-source-event:" + source_identity,))
        # This lock is per correlation identity, never shared with batch rules or AI.
        correlation = digest([tenant, alert["source"], alert["fingerprint"], alert["service"], alert["environment"]])
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops-alert:" + correlation,))
        previous = conn.execute(
            "SELECT * FROM alerts WHERE tenant=%s AND source=%s AND source_event_id=%s",
            (tenant, alert["source"], alert["source_event_id"]),
        ).fetchone()
        if previous:
            require(previous["payload_hash"] == digest(alert), "IDEMPOTENCY_CONFLICT", "Source event ID has different content")
            return {"incident": self.incident(conn, tenant, previous["incident_id"]), "duplicate": True}
        catalog, settings_row = self.catalog(conn, tenant), self.settings(conn, tenant)
        settings = settings_row["body"]
        priority, priority_basis = classify(alert, catalog, settings)
        existing = conn.execute(
            "SELECT i.* FROM alerts a JOIN incidents i ON i.tenant=a.tenant AND i.id=a.incident_id "
            "WHERE a.tenant=%s AND a.source=%s AND a.fingerprint=%s AND i.service=%s AND i.environment=%s "
            "AND i.status IN ('open','in_progress') AND a.received_at>=%s "
            "ORDER BY a.received_at DESC LIMIT 1 FOR UPDATE OF i",
            (tenant, alert["source"], alert["fingerprint"], alert["service"], alert["environment"],
             now - timedelta(seconds=settings["correlation_seconds"])),
        ).fetchone() if settings["correlation_seconds"] else None
        if existing:
            incident = existing
            if alert["state"] == "firing" and PRIORITIES.index(priority) < PRIORITIES.index(existing["priority"]):
                due = min(existing["next_escalation_at"] or now, now + timedelta(seconds=settings["ack_seconds"][priority]))
                conn.execute(
                    "UPDATE incidents SET priority=%s,priority_basis=%s,version=version+1,next_escalation_at=%s WHERE tenant=%s AND id=%s",
                    (priority, jb(priority_basis), due, tenant, incident["id"]),
                )
                incident = self.incident(conn, tenant, incident["id"])
                self.enqueue_notification(conn, incident, f"{incident['id']}:priority:{incident['version']}", "priority_changed", incident["primary_operator_id"])
                event(conn, tenant, incident["id"], "incident.priority_changed", {"priority": priority, "basis": priority_basis})
        else:
            assignment = route(alert, priority, catalog, settings, now)
            id = identifier()
            snapshot = {"settings_version": settings_row["version"], **settings}
            conn.execute(
                "INSERT INTO incidents(tenant,id,service,environment,priority,summary,alert,priority_basis,assignment_basis,"
                "service_owner_team_id,assigned_team_id,primary_operator_id,assignment_source,opened_at,assigned_at,"
                "next_escalation_at,policy_snapshot) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (tenant, id, alert["service"], alert["environment"], priority, alert["summary"], jb(alert), jb(priority_basis),
                 jb(assignment), assignment["service_owner_team_id"], assignment["team_id"], assignment["operator_id"],
                 assignment["source"], now, now if assignment["operator_id"] else None,
                 now + timedelta(seconds=settings["ack_seconds"][priority]) if assignment["operator_id"] else now, jb(snapshot)),
            )
            incident = self.incident(conn, tenant, id)
            kind = "assigned" if assignment["operator_id"] else "configuration_failure"
            self.enqueue_notification(conn, incident, f"{id}:initial", kind, assignment["operator_id"])
            event(conn, tenant, id, "incident.created", {"priority": priority, "assignment": assignment})
            self.create_task_in(conn, incident, "rca", 1)
            if assignment["gap"]:
                self.create_task_in(conn, incident, "routing", 1)
        conn.execute(
            "INSERT INTO alerts(tenant,source,source_event_id,fingerprint,payload_hash,body,incident_id,received_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant, alert["source"], alert["source_event_id"], alert["fingerprint"], digest(alert), jb(alert), incident["id"], now),
        )
        event(conn, tenant, incident["id"], "alert." + alert["state"], {"source": alert["source"], "source_event_id": alert["source_event_id"]})
        return {"incident": incident, "duplicate": False}

    def get_incident(self, tenant, id):
        with self.db.transaction() as conn:
            incident = self.incident(conn, tenant, id)
            incident["tasks"] = conn.execute(
                "SELECT id,kind,revision,status,delivery_state,result_id,created_at,heartbeat_at,last_error FROM ai_tasks "
                "WHERE tenant=%s AND incident_id=%s ORDER BY created_at,id", (tenant, id),
            ).fetchall()
            incident["notifications"] = conn.execute(
                "SELECT id,kind,recipient_id,status,attempt,accepted_at,last_error FROM notification_jobs "
                "WHERE tenant=%s AND incident_id=%s ORDER BY available_at,id", (tenant, id),
            ).fetchall()
            incident["conclusions"] = conn.execute(
                "SELECT * FROM conclusions WHERE tenant=%s AND incident_id=%s ORDER BY version DESC", (tenant, id),
            ).fetchall()
            return incident

    def list_incidents(self, tenant, priority=None, status=None, operator=None, after="", limit=50):
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM incidents WHERE tenant=%s AND id>%s AND (%s::text IS NULL OR priority=%s) "
                "AND (%s::text IS NULL OR status=%s) AND (%s::text IS NULL OR primary_operator_id=%s) ORDER BY id LIMIT %s",
                (tenant, after, priority, priority, status, status, operator, operator, limit + 1),
            ).fetchall()
            return {"items": rows[:limit], "next": rows[limit-1]["id"] if len(rows) > limit else None}

    def acknowledge(self, tenant, id, actor, expected_version, key, admin=False):
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                self.check_handler(incident, actor, admin)
                require(incident["status"] in ("open", "in_progress"), "INVALID_STATE", "Incident is not active")
                require(incident["primary_operator_id"] is not None, "UNASSIGNED", "Assign a responsible operator first")
                require(incident["assignment_version"] == expected_version, "VERSION_CONFLICT", "Assignment changed")
                if not incident["acknowledged_at"]:
                    conn.execute(
                        "UPDATE incidents SET acknowledged_at=%s,acknowledged_by=%s,status='in_progress',version=version+1,"
                        "next_escalation_at=NULL WHERE tenant=%s AND id=%s",
                        (self.now(), actor, tenant, id),
                    )
                    event(conn, tenant, id, "incident.acknowledged", {"operator_id": actor}, actor)
                return self.incident(conn, tenant, id)
            return operation(conn, tenant, key, {"action": "acknowledge", "id": id, "actor": actor, "version": expected_version}, apply)

    def assign_in(self, conn, incident, team, person, source, reason, actor, acknowledged=False):
        require(eligible(self.catalog(conn, incident["tenant"]), person, team, incident["alert"]),
                "CANDIDATE_INELIGIBLE", "Operator is not eligible for this service and environment")
        tenant, id = incident["tenant"], incident["id"]
        conn.execute(
            "UPDATE incidents SET assigned_team_id=%s,primary_operator_id=%s,assignment_source=%s,"
            "assignment_version=assignment_version+1,version=version+1,manual_pinned=%s,"
            "acknowledged_at=%s,acknowledged_by=%s,assigned_at=COALESCE(assigned_at,%s),"
            "next_escalation_at=%s WHERE tenant=%s AND id=%s",
            (team, person, source, source == "manual", self.now() if acknowledged else None,
             person if acknowledged else None, self.now(),
             None if acknowledged else min(incident["next_escalation_at"] or self.now(),
                                            self.now() + timedelta(seconds=incident["policy_snapshot"]["ack_seconds"][incident["priority"]])),
             tenant, id),
        )
        conn.execute("UPDATE handoffs SET status='superseded' WHERE tenant=%s AND incident_id=%s AND status='pending'", (tenant, id))
        updated = self.incident(conn, tenant, id)
        event(conn, tenant, id, "incident.assigned", {"before": incident["primary_operator_id"], "team_id": team,
              "operator_id": person, "source": source, "reason": reason, "version": updated["assignment_version"]}, actor)
        self.enqueue_notification(conn, updated, f"{id}:assignment:{updated['assignment_version']}", "assigned", person)
        return updated

    def claim_escalation(self, tenant, id, actor, value, key):
        with self.db.transaction() as conn:
            def claim():
                incident = self.incident(conn, tenant, id, True)
                require(incident["status"] == "open" and incident["acknowledged_at"] is None,
                        "ALREADY_CLAIMED", "An acknowledged incident requires a confirmed handoff")
                require(incident["assignment_version"] == value["expected_version"], "VERSION_CONFLICT", "Assignment changed")
                notice = conn.execute("SELECT * FROM notification_jobs WHERE tenant=%s AND incident_id=%s AND id=%s",
                                      (tenant, id, value["notification_id"])).fetchone()
                require(notice and notice["kind"] == "escalation" and notice["recipient_id"] == actor
                        and notice["status"] in ("provider_accepted", "delivered")
                        and notice["body"]["assignment_version"] == incident["assignment_version"],
                        "FORBIDDEN", "Only a current escalation recipient may take over", 403)
                catalog = self.catalog(conn, tenant)
                team = catalog.get("operators", {}).get(actor, {}).get("body", {}).get("team_id")
                self.assign_in(conn, incident, team, actor, "escalation", "Escalation recipient accepted responsibility", actor, True)
                conn.execute("UPDATE incidents SET status='in_progress' WHERE tenant=%s AND id=%s", (tenant, id))
                event(conn, tenant, id, "incident.escalation_accepted", {"notification_id": notice["id"], "operator_id": actor}, actor)
                return self.incident(conn, tenant, id)
            return operation(conn, tenant, key, {"action": "claim_escalation", "id": id, "actor": actor, "value": value}, claim)

    def assign(self, tenant, id, value, actor, key, admin=False):
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                require(admin, "FORBIDDEN", "Only dispatchers can directly assign unclaimed incidents", 403)
                require(not incident["acknowledged_at"], "HANDOFF_REQUIRED", "Use an acknowledged handoff")
                require(incident["status"] == "open", "INVALID_STATE", "Incident is not open")
                require(incident["assignment_version"] == value["expected_version"], "VERSION_CONFLICT", "Assignment changed")
                return self.assign_in(conn, incident, value["team_id"], value["operator_id"], "manual", value["reason"], actor)
            return operation(conn, tenant, key, {"action": "assign", "id": id, "value": value, "actor": actor}, apply)

    def handoff(self, tenant, id, value, actor, key, admin=False):
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                self.check_handler(incident, actor, admin)
                require(incident["acknowledged_at"] and incident["status"] == "in_progress", "INVALID_STATE", "A handoff requires an active owner")
                require(incident["assignment_version"] == value["expected_version"], "VERSION_CONFLICT", "Assignment changed")
                require(eligible(self.catalog(conn, tenant), value["operator_id"], value["team_id"], incident["alert"]),
                        "CANDIDATE_INELIGIBLE", "Target operator is not eligible")
                require(value["operator_id"] != incident["primary_operator_id"], "INVALID_TARGET", "Handoff requires a different operator", 422)
                conn.execute("UPDATE handoffs SET status='superseded' WHERE tenant=%s AND incident_id=%s AND status='pending'", (tenant, id))
                handoff_id = identifier()
                conn.execute(
                    "INSERT INTO handoffs(tenant,id,incident_id,from_operator_id,to_operator_id,to_team_id,assignment_version,reason) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (tenant, handoff_id, id, incident["primary_operator_id"], value["operator_id"], value["team_id"],
                     incident["assignment_version"], value["reason"]),
                )
                self.enqueue_notification(conn, incident, f"handoff:{handoff_id}", "handoff_requested", value["operator_id"])
                event(conn, tenant, id, "incident.handoff_requested", {"handoff_id": handoff_id, "to": value["operator_id"]}, actor)
                return {"id": handoff_id, "status": "pending", "primary_operator_id": incident["primary_operator_id"]}
            return operation(conn, tenant, key, {"action": "handoff", "id": id, "value": value, "actor": actor}, apply)

    def accept_handoff(self, tenant, id, actor, key):
        with self.db.transaction() as conn:
            def apply():
                handoff = conn.execute("SELECT * FROM handoffs WHERE tenant=%s AND id=%s", (tenant, id)).fetchone()
                require(handoff, "NOT_FOUND", "Handoff not found", 404)
                incident = self.incident(conn, tenant, handoff["incident_id"], True)
                require(handoff["to_operator_id"] == actor, "FORBIDDEN", "Only the proposed operator can accept", 403)
                current = conn.execute("SELECT * FROM handoffs WHERE tenant=%s AND id=%s", (tenant, id)).fetchone()
                require(current["status"] == "pending" and incident["status"] == "in_progress"
                        and incident["assignment_version"] == handoff["assignment_version"], "VERSION_CONFLICT", "Handoff is no longer current")
                updated = self.assign_in(conn, incident, handoff["to_team_id"], actor, "manual", handoff["reason"], actor, True)
                conn.execute("UPDATE handoffs SET status='accepted' WHERE tenant=%s AND id=%s", (tenant, id))
                event(conn, tenant, incident["id"], "incident.handoff_completed", {"handoff_id": id}, actor)
                return updated
            return operation(conn, tenant, key, {"action": "accept_handoff", "id": id, "actor": actor}, apply)

    def transition(self, tenant, id, value, actor, key, admin=False):
        transitions = {"open": {"in_progress", "cancelled"}, "in_progress": {"resolved", "cancelled"},
                       "resolved": {"closed", "open"}, "closed": {"open"}, "cancelled": {"open"}}
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                self.check_handler(incident, actor, admin)
                require(incident["version"] == value["expected_version"], "VERSION_CONFLICT", "Incident changed")
                target = value["status"]
                require(target in transitions[incident["status"]], "INVALID_STATE", "Invalid lifecycle transition")
                require(target != "in_progress" or incident["acknowledged_at"], "ACK_REQUIRED", "Acknowledge first")
                conn.execute(
                    "UPDATE incidents SET status=%s,version=version+1,resolved_at=%s,closed_at=%s,"
                    "next_escalation_at=%s WHERE tenant=%s AND id=%s",
                    (target, self.now() if target == "resolved" else incident["resolved_at"],
                     self.now() if target in ("closed", "cancelled") else None,
                     self.now() if target == "open" else None, tenant, id),
                )
                if target == "open":
                    conn.execute("UPDATE incidents SET acknowledged_at=NULL,acknowledged_by=NULL,resolved_at=NULL WHERE tenant=%s AND id=%s", (tenant, id))
                if target in ("resolved", "closed", "cancelled"):
                    conn.execute(
                        "UPDATE ai_tasks SET cancel_requested=true,status=CASE WHEN status IN ('queued','recovering') THEN 'cancelled' ELSE status END "
                        "WHERE tenant=%s AND incident_id=%s AND status IN ('queued','starting','running','recovering')", (tenant, id),
                    )
                event(conn, tenant, id, "incident." + target, {"note": value["note"]}, actor)
                return self.incident(conn, tenant, id)
            return operation(conn, tenant, key, {"action": "transition", "id": id, "value": value, "actor": actor}, apply)

    def set_priority(self, tenant, id, value, actor, key):
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                require(incident["version"] == value["expected_version"], "VERSION_CONFLICT", "Incident changed")
                require(incident["status"] in ("open", "in_progress"), "INVALID_STATE", "Incident is not active")
                due = incident["next_escalation_at"]
                if not incident["acknowledged_at"]:
                    due = min(due or self.now(), self.now() + timedelta(seconds=incident["policy_snapshot"]["ack_seconds"][value["priority"]]))
                conn.execute("UPDATE incidents SET priority=%s,priority_basis=%s,version=version+1,next_escalation_at=%s WHERE tenant=%s AND id=%s",
                             (value["priority"], jb([{"source": "manual", "reason": value["reason"], "actor": actor}]), due, tenant, id))
                updated = self.incident(conn, tenant, id)
                event(conn, tenant, id, "incident.priority_changed", value, actor)
                self.enqueue_notification(conn, updated, f"{id}:priority:{updated['version']}", "priority_changed", updated["primary_operator_id"])
                return updated
            return operation(conn, tenant, key, {"action": "priority", "id": id, "value": value, "actor": actor}, apply)

    def collaborators(self, tenant, id, value, actor, key, admin=False):
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                self.check_handler(incident, actor, admin)
                require(incident["version"] == value["expected_version"], "VERSION_CONFLICT", "Incident changed")
                catalog = self.catalog(conn, tenant)
                for person in value["operator_ids"]:
                    team = catalog.get("operators", {}).get(person, {}).get("body", {}).get("team_id")
                    require(team and eligible(catalog, person, team, incident["alert"]), "CANDIDATE_INELIGIBLE", "Collaborator is not eligible")
                conn.execute("UPDATE incidents SET collaborators=%s,version=version+1 WHERE tenant=%s AND id=%s",
                             (jb(sorted(set(value["operator_ids"]))), tenant, id))
                event(conn, tenant, id, "incident.collaborators_changed", value, actor)
                return self.incident(conn, tenant, id)
            return operation(conn, tenant, key, {"action": "collaborators", "id": id, "value": value, "actor": actor}, apply)
