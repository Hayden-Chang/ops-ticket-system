import re

from ops.core import digest, identifier, jb, require, serial
from ops.models import Change, LogRecord, Span
from ops.injections import SOURCE as INJECTION_SOURCE, injection_scope


def redact(text):
    text = re.sub(r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s,;]+", r"\1[REDACTED]", text)
    return re.sub(r"(?i)((?:password|api[_-]?key|access[_-]?token|secret)\s*[:=]\s*)[^\s,;]+", r"\1[REDACTED]", text)


class EvidenceMixin:
    def ingest_observability(self, tenant, kind, values):
        with self.db.transaction() as conn:
            return self.ingest_observability_in(conn, tenant, kind, values)

    def ingest_observability_in(self, conn, tenant, kind, values):
        require(0 < len(values) <= 100, "BATCH_LIMIT", "Supply 1 to 100 records", 422)
        model = {"logs": LogRecord, "spans": Span, "changes": Change}.get(kind)
        require(model, "NOT_FOUND", "Unknown observation kind", 404)
        values = [model.model_validate(value).document() for value in values]
        # Serialize only redeliveries of the same immutable source identity.
        # Sort batches to prevent inverse lock order between ingestion clients.
        keys = [digest([tenant, kind, *(value.get(k) for k in
                 (("source", "record_id") if kind == "logs" else ("environment", "trace_id", "span_id") if kind == "spans" else ("id",)))])
                for value in values]
        for key in sorted(set(keys)):
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops-observation:" + key,))
        for value in values:
            if kind == "logs":
                value["text"] = redact(value["text"])
                signature = digest(value)
                old = conn.execute("SELECT content_hash FROM log_records WHERE tenant=%s AND source=%s AND record_id=%s",
                                   (tenant, value["source"], value["record_id"])).fetchone()
                if old:
                    require(old["content_hash"] == signature, "IMMUTABLE_SOURCE", "A source log ID cannot change content")
                    continue
                conn.execute(
                    "INSERT INTO log_records(tenant,source,record_id,service,environment,instance,stream,position,occurred_at,"
                    "level,text,trace_id,span_id,content_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (tenant, value["source"], value["record_id"], value["service"], value["environment"], value["instance"],
                     value["stream"], value["position"], value["occurred_at"], value["level"], value["text"],
                     value["trace_id"], value["span_id"], signature),
                )
            elif kind == "spans":
                signature = digest(value)
                old = conn.execute("SELECT content_hash FROM trace_spans WHERE tenant=%s AND environment=%s AND trace_id=%s AND span_id=%s",
                                   (tenant, value["environment"], value["trace_id"], value["span_id"])).fetchone()
                if old:
                    require(old["content_hash"] == signature, "IMMUTABLE_SOURCE", "A completed span cannot change content")
                    continue
                conn.execute(
                    "INSERT INTO trace_spans(tenant,environment,trace_id,span_id,service,started_at,body,content_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (tenant, value["environment"], value["trace_id"], value["span_id"], value["service"], value["started_at"], jb(value), signature),
                )
            else:
                old = conn.execute("SELECT body FROM changes WHERE tenant=%s AND id=%s", (tenant, value["id"])).fetchone()
                if old:
                    require(digest(old["body"]) == digest(value), "IMMUTABLE_SOURCE", "Change record cannot change content")
                    continue
                conn.execute("INSERT INTO changes(tenant,id,service,environment,occurred_at,body) VALUES (%s,%s,%s,%s,%s,%s)",
                             (tenant, value["id"], value["service"], value["environment"], value["occurred_at"], jb(value)))
        return {"accepted": len(values)}

    def trace_scope(self, conn, task):
        traces = set(task["input"]["trace_ids"])
        for row in conn.execute(
            "SELECT DISTINCT l.body->>'trace_id' AS trace_id FROM evidence_lines l "
            "JOIN evidence_snapshots s ON s.id=l.snapshot_id WHERE s.task_id=%s", (task["id"],),
        ):
            if row["trace_id"]:
                traces.add(row["trace_id"])
        return traces

    def service_scope(self, conn, task):
        services = {task["input"]["incident"]["service"]}
        traces = list(self.trace_scope(conn, task))
        if traces:
            rows = conn.execute(
                "SELECT service FROM trace_spans WHERE tenant=%s AND environment=%s AND trace_id=ANY(%s) "
                "AND started_at BETWEEN %s AND %s UNION "
                "SELECT service FROM log_records WHERE tenant=%s AND environment=%s AND trace_id=ANY(%s) "
                "AND occurred_at BETWEEN %s AND %s",
                (task["tenant"], task["input"]["incident"]["environment"], traces, task["input"]["window_start"], task["input"]["window_end"],
                 task["tenant"], task["input"]["incident"]["environment"], traces, task["input"]["window_start"], task["input"]["window_end"]),
            )
            services.update(row["service"] for row in rows)
        return services

    def snapshot(self, conn, task, query, records, truncated):
        snapshot_id = identifier()
        lines, size = [], 0
        for record in records:
            for index, text in enumerate(record["text"].splitlines(), 1):
                body = {key: serial(record.get(key)) for key in (
                    "source", "record_id", "service", "environment", "instance", "stream", "position", "occurred_at", "trace_id", "span_id", "level",
                )}
                body.update({"source_record_line": index, "text": text})
                size += len(text.encode())
                if len(lines) >= 500 or size > 256000:
                    truncated = True
                    break
                lines.append({"id": identifier(), "snapshot_id": snapshot_id, "line": len(lines) + 1, "body": body})
            if truncated and (len(lines) >= 500 or size > 256000):
                break
        conn.execute("INSERT INTO evidence_snapshots(id,task_id,query,truncated) VALUES (%s,%s,%s,%s)",
                     (snapshot_id, task["id"], jb(query), truncated))
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO evidence_lines(id,snapshot_id,line,body,content_hash) VALUES (%s,%s,%s,%s,%s)",
                [(line["id"], snapshot_id, line["line"], jb(line["body"]), digest(line["body"])) for line in lines],
            )
        return {"snapshot_id": snapshot_id, "lines": lines[:50], "next_line": 51 if len(lines) > 50 else None,
                "total_lines": len(lines), "truncated": truncated, "query": query}

    def search_logs(self, conn, task, params):
        service = params.get("service", task["input"]["incident"]["service"])
        require(service in self.service_scope(conn, task), "SCOPE_DENIED", "Service is outside this incident's observed trace", 403)
        limit, offset = self.page(params, maximum=50)
        trace = params.get("trace_id")
        scope = injection_scope(task)
        if trace:
            require(trace in self.trace_scope(conn, task), "SCOPE_DENIED", "Trace has not been observed for this task", 403)
        rows = conn.execute(
            "SELECT * FROM log_records WHERE tenant=%s AND environment=%s AND service=%s "
            "AND occurred_at BETWEEN %s AND %s AND (%s::text IS NULL OR trace_id=%s) "
            "AND (%s::text IS NULL OR level=%s) "
            "AND (%s::text IS NULL OR (source=%s AND starts_with(record_id,%s))) "
            "ORDER BY occurred_at,source,record_id LIMIT %s OFFSET %s",
            (task["tenant"], task["input"]["incident"]["environment"], service, task["input"]["window_start"],
             task["input"]["window_end"], trace, trace, params.get("level"), params.get("level"),
             scope, INJECTION_SOURCE, scope + ":" if scope else None, limit+1, offset),
        ).fetchall()
        result = self.snapshot(conn, task, {"tool": "search_logs", **params, "service": service,
                                          "window_start": task["input"]["window_start"], "window_end": task["input"]["window_end"]},
                               rows[:limit], len(rows) > limit)
        result["next_offset"] = offset + limit if len(rows) > limit else None
        return result

    def read_context(self, conn, task, params):
        evidence = conn.execute(
            "SELECT l.body FROM evidence_lines l JOIN evidence_snapshots s ON s.id=l.snapshot_id "
            "WHERE l.id=%s AND s.task_id=%s", (params.get("evidence_id"), task["id"]),
        ).fetchone()
        require(evidence, "EVIDENCE_INVALID", "Use evidence retrieved by this task", 422)
        body = evidence["body"]
        before, after = params.get("before", 20), params.get("after", 20)
        require(type(before) is int and type(after) is int and 0 <= before <= 50 and 0 <= after <= 50,
                "QUERY_LIMIT", "Context limits must be between 0 and 50", 422)
        # Read the same instance and stream, including other traces and non-error levels.
        prefix = (
            "SELECT * FROM log_records WHERE tenant=%s AND source=%s AND service=%s AND environment=%s "
            "AND instance=%s AND stream=%s AND occurred_at BETWEEN %s AND %s "
        )
        source = (task["tenant"], body["source"], body["service"], body["environment"], body["instance"], body["stream"],
                  task["input"]["window_start"], task["input"]["window_end"])
        previous = conn.execute(prefix + "AND position<=%s ORDER BY position DESC LIMIT %s",
                                (*source, body["position"], before+1)).fetchall()
        following = conn.execute(prefix + "AND position>%s ORDER BY position LIMIT %s",
                                 (*source, body["position"], after)).fetchall()
        rows = list(reversed(previous)) + following
        return self.snapshot(conn, task, {"tool": "read_log_context", **params}, rows, False)

    def get_trace(self, conn, task, params):
        trace = params.get("trace_id")
        require(trace in self.trace_scope(conn, task), "SCOPE_DENIED", "Trace is not part of this incident", 403)
        limit, offset = self.page(params, maximum=100)
        rows = conn.execute(
            "SELECT body FROM trace_spans WHERE tenant=%s AND environment=%s AND trace_id=%s "
            "AND started_at BETWEEN %s AND %s ORDER BY started_at,span_id LIMIT %s OFFSET %s",
            (task["tenant"], task["input"]["incident"]["environment"], trace, task["input"]["window_start"],
             task["input"]["window_end"], limit+1, offset),
        ).fetchall()
        return {"trace_id": trace, "spans": [row["body"] for row in rows[:limit]],
                "next_offset": offset+limit if len(rows)>limit else None,
                "truncated": len(rows)>limit, "missing": not rows,
                "completeness": "observed_spans_only; upstream sampling may omit spans"}

    def read_snapshot(self, conn, task, params):
        snapshot = conn.execute("SELECT * FROM evidence_snapshots WHERE id=%s AND task_id=%s",
                                (params.get("snapshot_id"), task["id"])).fetchone()
        require(snapshot, "EVIDENCE_INVALID", "Snapshot is outside this task", 422)
        offset = params.get("line", 1)
        require(type(offset) is int and offset >= 1, "QUERY_LIMIT", "line must be positive", 422)
        rows = conn.execute("SELECT * FROM evidence_lines WHERE snapshot_id=%s AND line>=%s ORDER BY line LIMIT 51",
                            (snapshot["id"], offset)).fetchall()
        return {"snapshot_id": snapshot["id"], "lines": rows[:50], "next_line": rows[49]["line"]+1 if len(rows)>50 else None,
                "truncated": snapshot["truncated"]}

    def get_evidence(self, tenant, id):
        with self.db.transaction() as conn:
            evidence = conn.execute(
                "SELECT l.*,s.query,s.created_at,s.truncated,t.incident_id FROM evidence_lines l "
                "JOIN evidence_snapshots s ON s.id=l.snapshot_id JOIN ai_tasks t ON t.id=s.task_id "
                "WHERE t.tenant=%s AND l.id=%s", (tenant, id),
            ).fetchone()
            require(evidence, "NOT_FOUND", "Evidence not found", 404)
            return evidence
