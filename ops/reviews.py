from ops.core import event, identifier, jb, operation, require


class ReviewMixin:
    def get_report(self, tenant, id):
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM reports WHERE tenant=%s AND id=%s", (tenant, id)).fetchone()
            require(row, "NOT_FOUND", "Report not found", 404)
            row["reviews"] = conn.execute("SELECT * FROM report_reviews WHERE report_id=%s ORDER BY created_at,id", (id,)).fetchall()
            ids = list({id for h in row["body"]["hypotheses"] for id in h["evidence_ids"]})
            row["evidence"] = conn.execute("SELECT * FROM evidence_lines WHERE id=ANY(%s)", (ids,)).fetchall() if ids else []
            return row

    def conclusion_in(self, conn, incident, root_cause, handling, actor, reason, origin, source_report=None):
        id, version = identifier(), incident["conclusion_version"] + 1
        conn.execute(
            "INSERT INTO conclusions(id,tenant,incident_id,version,origin,source_report_id,root_cause,handling,author,reason) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (id, incident["tenant"], incident["id"], version, origin, source_report, root_cause, handling, actor, reason),
        )
        conn.execute("UPDATE incidents SET conclusion_version=%s,final_conclusion_id=%s,version=version+1 WHERE tenant=%s AND id=%s",
                     (version, id, incident["tenant"], incident["id"]))
        event(conn, incident["tenant"], incident["id"], "incident.conclusion_changed", {"id": id, "version": version, "origin": origin}, actor)
        return {"id": id, "version": version, "origin": origin}

    def review_report(self, tenant, id, value, actor, key, admin=False):
        with self.db.transaction() as conn:
            def apply():
                report = conn.execute("SELECT * FROM reports WHERE tenant=%s AND id=%s", (tenant, id)).fetchone()
                require(report, "NOT_FOUND", "Report not found", 404)
                incident = self.incident(conn, tenant, report["incident_id"], True)
                self.check_handler(incident, actor, admin)
                require(report["version"] == value["report_version"], "VERSION_CONFLICT", "Report version changed")
                require(incident["conclusion_version"] == value["expected_conclusion_version"], "VERSION_CONFLICT", "Final conclusion changed")
                current = conn.execute("SELECT review_status FROM reports WHERE id=%s FOR UPDATE", (id,)).fetchone()
                require(current["review_status"] == "pending", "ALREADY_REVIEWED", "This exact report version was already reviewed")
                review_id = identifier()
                conn.execute("INSERT INTO report_reviews(id,report_id,reviewer,decision,body) VALUES (%s,%s,%s,%s,%s)",
                             (review_id, id, actor, value["decision"], jb(value)))
                conn.execute("UPDATE reports SET review_status=%s WHERE id=%s", (value["decision"], id))
                conclusion = None
                if value["decision"] == "accepted":
                    body = report["body"]
                    root = "\n".join(h["statement"] for h in body["hypotheses"]) or ("根因未确定：" + "; ".join(body["gaps"]))
                    conclusion = self.conclusion_in(conn, incident, root, body["handling"], actor, value["reason"], "accepted_ai", id)
                elif value.get("root_cause"):
                    conclusion = self.conclusion_in(conn, incident, value["root_cause"], value["handling"], actor, value["reason"], "manual", id)
                event(conn, tenant, incident["id"], "analysis.reviewed", {"report_id": id, "decision": value["decision"], "review_id": review_id}, actor)
                return {"review_id": review_id, "decision": value["decision"], "conclusion": conclusion}
            return operation(conn, tenant, key, {"action": "review", "report_id": id, "value": value, "actor": actor}, apply)

    def write_conclusion(self, tenant, id, value, actor, key, admin=False):
        with self.db.transaction() as conn:
            def apply():
                incident = self.incident(conn, tenant, id, True)
                self.check_handler(incident, actor, admin)
                require(incident["conclusion_version"] == value["expected_conclusion_version"], "VERSION_CONFLICT", "Final conclusion changed")
                return self.conclusion_in(conn, incident, value["root_cause"], value["handling"], actor, value["reason"], "manual")
            return operation(conn, tenant, key, {"action": "conclusion", "id": id, "value": value, "actor": actor}, apply)
