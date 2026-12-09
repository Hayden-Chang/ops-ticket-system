import os
from datetime import timedelta

import httpx

from ops.core import event, identifier, jb, require
from ops.rules import eligible, oncall_candidates


class WebhookTransport:
    """The configured receiver owns phone/chat delivery and idempotent acceptance."""
    def __init__(self, url=None, token=None, timeout=5):
        self.url = url or os.environ["OPS_NOTIFICATION_URL"]
        self.token = token or os.getenv("OPS_NOTIFICATION_TOKEN", "")
        self.timeout = timeout

    def send(self, job):
        headers = {"Idempotency-Key": job["operation_key"]}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
            response = client.post(self.url, json={"tenant": job["tenant"], **job["body"]}, headers=headers)
            response.raise_for_status()
            receipt = response.json()
            require(isinstance(receipt, dict) and isinstance(receipt.get("receipt_id"), str),
                    "INVALID_RECEIPT", "Notification receiver must return receipt_id", 502)
            return {"receipt_id": receipt["receipt_id"], "delivered": receipt.get("delivered") is True}


class NotificationMixin:
    def escalate_due(self, lane="p0", limit=25):
        require(lane in ("p0", "standard"), "INVALID_LANE", "Unknown notification lane", 422)
        count = 0
        with self.db.transaction() as conn:
            incidents = conn.execute(
                "SELECT * FROM incidents WHERE acknowledged_at IS NULL AND status IN ('open','in_progress') "
                "AND next_escalation_at<=%s AND ((%s='p0' AND priority='P0') OR (%s='standard' AND priority<>'P0')) "
                "ORDER BY priority,next_escalation_at,id FOR UPDATE SKIP LOCKED LIMIT %s",
                (self.now(), lane, lane, limit),
            ).fetchall()
            for incident in incidents:
                tenant, id = incident["tenant"], incident["id"]
                settings = incident["policy_snapshot"]
                level = incident["escalation_level"] + 1
                catalog = self.catalog(conn, tenant)
                people = []
                if level == 1 and incident["assigned_team_id"]:
                    people.extend(oncall_candidates(catalog, incident["assigned_team_id"], incident["alert"], self.now()))
                if settings.get("fallback_team_id"):
                    people.extend(oncall_candidates(catalog, settings["fallback_team_id"], incident["alert"], self.now()))
                people.extend(settings["emergency_operator_ids"])
                targets = []
                for person in dict.fromkeys(people):
                    team = catalog.get("operators", {}).get(person, {}).get("body", {}).get("team_id")
                    if person != incident["primary_operator_id"] and team and eligible(catalog, person, team, incident["alert"]):
                        targets.append(person)
                # A control-room notification remains explicit when configuration has no valid target.
                for person in targets or [None]:
                    self.enqueue_notification(conn, incident, f"{id}:escalation:{level}:{person or 'control-room'}",
                                              "escalation", person, self.now())
                next_due = (incident["next_escalation_at"] + timedelta(seconds=settings["escalation_seconds"])
                            if level < settings["max_escalations"] else None)
                conn.execute("UPDATE incidents SET escalation_level=%s,next_escalation_at=%s WHERE tenant=%s AND id=%s",
                             (level, next_due, tenant, id))
                event(conn, tenant, id, "escalation.triggered", {"level": level, "due_at": incident["next_escalation_at"],
                      "targets": targets, "exhausted": next_due is None})
                count += 1
        return count

    def claim_notification(self, lane, worker):
        require(lane in ("p0", "standard"), "INVALID_LANE", "Unknown notification lane", 422)
        with self.db.transaction() as conn:
            return conn.execute(
                "WITH candidate AS (SELECT id FROM notification_jobs WHERE "
                "(status='pending' OR (status='sending' AND lease_until<%s)) AND available_at<=%s "
                "AND ((%s='p0' AND priority='P0') OR (%s='standard' AND priority<>'P0')) "
                "ORDER BY available_at,id FOR UPDATE SKIP LOCKED LIMIT 1) "
                "UPDATE notification_jobs n SET status='sending',owner=%s,lease_until=%s,attempt=attempt+1 "
                "FROM candidate c WHERE n.id=c.id RETURNING n.*",
                (self.now(), self.now(), lane, lane, worker, self.now() + timedelta(seconds=30)),
            ).fetchone()

    def notification_current(self, job):
        with self.db.transaction() as conn:
            incident = self.incident(conn, job["tenant"], job["incident_id"])
            active = incident["status"] in ("open", "in_progress")
            if job["kind"] == "escalation":
                active = active and not incident["acknowledged_at"]
            if job["kind"] == "assigned":
                active = active and incident["assignment_version"] == job["body"]["assignment_version"]
            if job["kind"] == "handoff_requested":
                active = active and bool(conn.execute(
                    "SELECT 1 FROM handoffs WHERE tenant=%s AND incident_id=%s AND to_operator_id=%s AND status='pending'",
                    (job["tenant"], job["incident_id"], job["recipient_id"]),
                ).fetchone())
            return bool(active)

    def finish_notification(self, job, receipt=None, error=None, skipped=False):
        with self.db.transaction() as conn:
            incident = self.incident(conn, job["tenant"], job["incident_id"], True)
            current = conn.execute("SELECT * FROM notification_jobs WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
            require(current["owner"] == job["owner"] and current["attempt"] == job["attempt"] and current["status"] == "sending",
                    "STALE_EXECUTION", "Notification claim changed")
            if skipped:
                status = "superseded"
            elif receipt:
                status = "delivered" if receipt.get("delivered") else "provider_accepted"
            else:
                status = "failed" if job["attempt"] >= incident["policy_snapshot"]["notification_max_attempts"] else "pending"
            conn.execute(
                "UPDATE notification_jobs SET status=%s,receipt=%s,last_error=%s,accepted_at=%s,available_at=%s,"
                "owner=NULL,lease_until=NULL WHERE id=%s",
                (status, jb(receipt) if receipt else None, error, self.now() if receipt else None,
                 self.now() + timedelta(seconds=min(60, 2 ** job["attempt"])), job["id"]),
            )
            event(conn, job["tenant"], job["incident_id"], "notification." + status,
                  {"notification_id": job["id"], "attempt": job["attempt"], "recipient_id": job["recipient_id"]})
            return status

    def deliver_next(self, lane, transport, worker=None):
        job = self.claim_notification(lane, worker or identifier())
        if not job:
            return None
        if not self.notification_current(job):
            return self.finish_notification(job, skipped=True)
        # No connection or database lock is held across network I/O.
        try:
            receipt = transport.send(job)
        except Exception as error:
            return self.finish_notification(job, error=f"{type(error).__name__}: notification delivery failed")
        return self.finish_notification(job, receipt=receipt)
