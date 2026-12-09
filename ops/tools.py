from ops.core import identifier, jb, operation, require
from ops.injections import injection_scope
from ops.rules import oncall_candidates

COMMON_TOOLS = {"get_incident", "get_operation_status"}
ROUTING_TOOLS = COMMON_TOOLS | {"get_service_ownership", "get_oncall", "search_responsibilities", "search_incident_cases", "submit_routing_proposal"}
RCA_TOOLS = COMMON_TOOLS | {"get_trace", "search_logs", "read_log_context", "read_evidence_snapshot", "get_recent_changes", "search_incident_cases", "submit_analysis_report"}

PARAMETERS = {
    "get_incident": set(), "get_service_ownership": set(),
    "get_oncall": {"team_id"}, "search_responsibilities": {"query", "limit", "offset"},
    "search_incident_cases": {"query", "limit", "offset"},
    "get_trace": {"trace_id", "limit", "offset"},
    "search_logs": {"service", "trace_id", "level", "limit", "offset"},
    "read_log_context": {"evidence_id", "before", "after"},
    "read_evidence_snapshot": {"snapshot_id", "line"},
    "get_recent_changes": {"service", "limit", "offset"},
    "get_operation_status": set(),
}


class ToolMixin:
    @staticmethod
    def page(params, maximum=50):
        limit, offset = params.get("limit", min(20, maximum)), params.get("offset", 0)
        require(type(limit) is int and type(offset) is int and 1 <= limit <= maximum and 0 <= offset <= 10000,
                "QUERY_LIMIT", "Invalid limit or offset", 422)
        return limit, offset

    def reference(self, conn, task, kind, body):
        id = identifier()
        conn.execute("INSERT INTO retrieval_refs(id,task_id,kind,body) VALUES (%s,%s,%s,%s)",
                     (id, task["id"], kind, jb(body)))
        return {"basis_id": id, **body}

    def execute_tool(self, tenant, id, worker, epoch, name, params, call_id):
        task = self.get_task(tenant, id)
        allowed = ROUTING_TOOLS if task["kind"] == "routing" else RCA_TOOLS
        require(name in allowed, "TOOL_FORBIDDEN", "Tool is not allowed for this task", 403)
        require(isinstance(params, dict), "INVALID_TOOL_INPUT", "Tool arguments must be an object", 422)
        if name == "submit_analysis_report":
            return self.submit_report(tenant, id, worker, epoch, params)
        if name == "submit_routing_proposal":
            return self.submit_proposal(tenant, id, worker, epoch, params)
        require(set(params) <= PARAMETERS[name], "INVALID_TOOL_INPUT", "Unknown tool argument", 422)
        with self.db.transaction() as conn:
            task = self.assert_run(conn, tenant, id, worker, epoch, active=name != "get_operation_status")
            if name == "get_operation_status":
                return {"status": task["status"], "result_id": task["result_id"]}

            def read():
                require(task["query_count"] < task["budget"]["max_queries"], "BUDGET_EXHAUSTED", "Tool query budget exhausted")
                conn.execute("UPDATE ai_tasks SET query_count=query_count+1 WHERE id=%s", (id,))
                if name == "get_incident":
                    return {"input": task["input"], "current": self.incident(conn, tenant, task["incident_id"])}
                if name == "get_service_ownership":
                    row = self.catalog(conn, tenant).get("services", {}).get(task["input"]["incident"]["service"])
                    return {"service": self.reference(conn, task, "catalog", {"kind": "services", **row}) if row else None}
                if name == "get_oncall":
                    team = params.get("team_id")
                    require(isinstance(team, str), "INVALID_TOOL_INPUT", "team_id is required", 422)
                    catalog = self.catalog(conn, tenant)
                    candidates = oncall_candidates(catalog, team, task["input"]["incident"]["alert"], self.now())
                    return {"candidates": [self.reference(conn, task, "catalog", {"kind": "operators", **catalog["operators"][person]})
                                           for person in candidates]}
                if name in ("search_responsibilities", "search_incident_cases"):
                    query = params.get("query", "")
                    require(isinstance(query, str) and len(query) <= 500, "QUERY_LIMIT", "query must be at most 500 characters", 422)
                    limit, offset = self.page(params)
                    kinds = ["teams", "operators"] if name == "search_responsibilities" else ["cases"]
                    # Parameterized substring search is an auditable baseline, not an invented semantic similarity score.
                    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                    rows = conn.execute(
                        "SELECT * FROM catalog WHERE tenant=%s AND kind=ANY(%s) AND body::text ILIKE %s "
                        "AND (kind<>'cases' OR (body->>'confirmed'='true' AND (body->>'confirmed_at')::timestamptz<=%s)) "
                        "ORDER BY kind,id LIMIT %s OFFSET %s",
                        (tenant, kinds, pattern, task["input"]["data_cutoff"], limit+1, offset),
                    ).fetchall()
                    return {"items": [self.reference(conn, task, "catalog", row) for row in rows[:limit]],
                            "next_offset": offset+limit if len(rows)>limit else None}
                if name == "get_trace":
                    return self.get_trace(conn, task, params)
                if name == "search_logs":
                    return self.search_logs(conn, task, params)
                if name == "read_log_context":
                    return self.read_context(conn, task, params)
                if name == "read_evidence_snapshot":
                    return self.read_snapshot(conn, task, params)
                if name == "get_recent_changes":
                    service = params.get("service", task["input"]["incident"]["service"])
                    require(service in self.service_scope(conn, task), "SCOPE_DENIED", "Service is outside the observed trace", 403)
                    limit, offset = self.page(params)
                    scope = injection_scope(task)
                    rows = conn.execute(
                        "SELECT body FROM changes WHERE tenant=%s AND service=%s AND environment=%s "
                        "AND occurred_at BETWEEN %s AND %s AND (%s::text IS NULL OR id=%s) ORDER BY occurred_at,id LIMIT %s OFFSET %s",
                        (tenant, service, task["input"]["incident"]["environment"], task["input"]["window_start"],
                         task["input"]["window_end"], scope, "inject-" + scope if scope else None, limit+1, offset),
                    ).fetchall()
                    return {"items": [row["body"] for row in rows[:limit]], "next_offset": offset+limit if len(rows)>limit else None}
                raise AssertionError("Unimplemented registered tool")
            return operation(conn, tenant, id + ":tool:" + call_id, {"name": name, "params": params}, read)
