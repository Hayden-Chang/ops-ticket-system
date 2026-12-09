CREATE TABLE IF NOT EXISTS catalog (
    tenant text NOT NULL, kind text NOT NULL, id text NOT NULL,
    version integer NOT NULL CHECK(version > 0), body jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant,kind,id)
);
CREATE TABLE IF NOT EXISTS catalog_history (
    tenant text NOT NULL, kind text NOT NULL, id text NOT NULL, version integer NOT NULL,
    body jsonb NOT NULL, actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant,kind,id,version)
);
CREATE TABLE IF NOT EXISTS settings (
    tenant text PRIMARY KEY, version integer NOT NULL, body jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS operation_receipts (
    tenant text NOT NULL, key text NOT NULL, payload_hash text NOT NULL,
    result jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(tenant,key)
);
CREATE TABLE IF NOT EXISTS incidents (
    tenant text NOT NULL, id text NOT NULL, service text NOT NULL, environment text NOT NULL,
    priority text NOT NULL CHECK(priority IN ('P0','P1','P2','P3')),
    status text NOT NULL DEFAULT 'open' CHECK(status IN ('open','in_progress','resolved','closed','cancelled')),
    summary text NOT NULL, alert jsonb NOT NULL, priority_basis jsonb NOT NULL, assignment_basis jsonb NOT NULL,
    service_owner_team_id text, assigned_team_id text, primary_operator_id text,
    assignment_source text NOT NULL, assignment_version integer NOT NULL DEFAULT 1,
    version integer NOT NULL DEFAULT 1, event_seq bigint NOT NULL DEFAULT 0, manual_pinned boolean NOT NULL DEFAULT false,
    acknowledged_at timestamptz, acknowledged_by text,
    opened_at timestamptz NOT NULL, assigned_at timestamptz, resolved_at timestamptz, closed_at timestamptz,
    next_escalation_at timestamptz, escalation_level integer NOT NULL DEFAULT 0,
    policy_snapshot jsonb NOT NULL, collaborators jsonb NOT NULL DEFAULT '[]',
    conclusion_version integer NOT NULL DEFAULT 0, final_conclusion_id text,
    PRIMARY KEY(tenant,id),
    CHECK ((assigned_team_id IS NULL) = (primary_operator_id IS NULL))
);
CREATE INDEX IF NOT EXISTS incidents_queue ON incidents(tenant,priority,status,opened_at,id);
CREATE INDEX IF NOT EXISTS incidents_due ON incidents(next_escalation_at) WHERE acknowledged_at IS NULL;
CREATE TABLE IF NOT EXISTS alerts (
    tenant text NOT NULL, source text NOT NULL, source_event_id text NOT NULL,
    fingerprint text NOT NULL, payload_hash text NOT NULL, body jsonb NOT NULL,
    incident_id text NOT NULL, received_at timestamptz NOT NULL,
    PRIMARY KEY(tenant,source,source_event_id),
    FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
CREATE INDEX IF NOT EXISTS alerts_correlation ON alerts(tenant,source,fingerprint,received_at DESC);
CREATE TABLE IF NOT EXISTS incident_events (
    seq bigint NOT NULL,
    tenant text NOT NULL, incident_id text NOT NULL, kind text NOT NULL,
    body jsonb NOT NULL, actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant,incident_id,seq), FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
CREATE INDEX IF NOT EXISTS incident_events_lookup ON incident_events(tenant,incident_id,seq);
CREATE TABLE IF NOT EXISTS handoffs (
    tenant text NOT NULL, id text NOT NULL, incident_id text NOT NULL,
    from_operator_id text NOT NULL, to_operator_id text NOT NULL, to_team_id text NOT NULL,
    assignment_version integer NOT NULL, reason text NOT NULL,
    status text NOT NULL DEFAULT 'pending', created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(tenant,id), FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_handoff ON handoffs(tenant,incident_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS notification_jobs (
    id text PRIMARY KEY, tenant text NOT NULL, incident_id text NOT NULL,
    operation_key text NOT NULL, priority text NOT NULL, kind text NOT NULL,
    recipient_id text, body jsonb NOT NULL,
    status text NOT NULL DEFAULT 'pending', available_at timestamptz NOT NULL,
    attempt integer NOT NULL DEFAULT 0, owner text, lease_until timestamptz,
    accepted_at timestamptz, receipt jsonb, last_error text,
    UNIQUE(tenant,operation_key), FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
CREATE INDEX IF NOT EXISTS notification_queue ON notification_jobs(priority,available_at,id)
    WHERE status IN ('pending','sending');
CREATE TABLE IF NOT EXISTS ai_tasks (
    id text PRIMARY KEY, tenant text NOT NULL, incident_id text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('routing','rca')), revision integer NOT NULL,
    session_id text NOT NULL UNIQUE, request_id text NOT NULL UNIQUE,
    status text NOT NULL DEFAULT 'queued', delivery_state text NOT NULL DEFAULT 'prepared',
    owner text, run_epoch integer NOT NULL DEFAULT 0, heartbeat_at timestamptz,
    input jsonb NOT NULL, budget jsonb NOT NULL, query_count integer NOT NULL DEFAULT 0,
    step_count integer NOT NULL DEFAULT 0, token_count integer NOT NULL DEFAULT 0,
    message_id text, last_error text, result_id text, started_at timestamptz, finished_at timestamptz,
    created_at timestamptz NOT NULL, cancel_requested boolean NOT NULL DEFAULT false,
    UNIQUE(tenant,incident_id,kind,revision), FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
CREATE INDEX IF NOT EXISTS ai_queue ON ai_tasks(created_at,id) WHERE status IN ('queued','recovering');
CREATE TABLE IF NOT EXISTS ai_events (
    task_id text NOT NULL REFERENCES ai_tasks(id), seq bigint NOT NULL,
    kind text NOT NULL, body jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(task_id,seq)
);
CREATE TABLE IF NOT EXISTS retrieval_refs (
    id text PRIMARY KEY, task_id text NOT NULL REFERENCES ai_tasks(id),
    kind text NOT NULL, body jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS log_records (
    tenant text NOT NULL, source text NOT NULL, record_id text NOT NULL, service text NOT NULL,
    environment text NOT NULL, instance text NOT NULL, stream text NOT NULL, position bigint NOT NULL,
    occurred_at timestamptz NOT NULL, level text NOT NULL, text text NOT NULL,
    trace_id text, span_id text, content_hash text NOT NULL,
    PRIMARY KEY(tenant,source,record_id),
    UNIQUE(tenant,source,service,environment,instance,stream,position)
);
CREATE INDEX IF NOT EXISTS logs_window ON log_records(tenant,environment,service,occurred_at,record_id);
CREATE INDEX IF NOT EXISTS logs_trace ON log_records(tenant,environment,trace_id,occurred_at);
CREATE TABLE IF NOT EXISTS trace_spans (
    tenant text NOT NULL, environment text NOT NULL, trace_id text NOT NULL, span_id text NOT NULL,
    service text NOT NULL, started_at timestamptz NOT NULL, body jsonb NOT NULL, content_hash text NOT NULL,
    PRIMARY KEY(tenant,environment,trace_id,span_id)
);
CREATE TABLE IF NOT EXISTS changes (
    tenant text NOT NULL, id text NOT NULL, service text NOT NULL, environment text NOT NULL,
    occurred_at timestamptz NOT NULL, body jsonb NOT NULL, PRIMARY KEY(tenant,id)
);
CREATE TABLE IF NOT EXISTS evidence_snapshots (
    id text PRIMARY KEY, task_id text NOT NULL REFERENCES ai_tasks(id), query jsonb NOT NULL,
    truncated boolean NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS evidence_lines (
    id text PRIMARY KEY, snapshot_id text NOT NULL REFERENCES evidence_snapshots(id),
    line integer NOT NULL, body jsonb NOT NULL, content_hash text NOT NULL,
    UNIQUE(snapshot_id,line)
);
CREATE TABLE IF NOT EXISTS reports (
    id text PRIMARY KEY, task_id text NOT NULL UNIQUE REFERENCES ai_tasks(id),
    tenant text NOT NULL, incident_id text NOT NULL, version integer NOT NULL,
    body jsonb NOT NULL, review_status text NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
CREATE TABLE IF NOT EXISTS routing_proposals (
    id text PRIMARY KEY, task_id text NOT NULL UNIQUE REFERENCES ai_tasks(id),
    tenant text NOT NULL, incident_id text NOT NULL, body jsonb NOT NULL, application jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS report_reviews (
    id text PRIMARY KEY, report_id text NOT NULL REFERENCES reports(id),
    reviewer text NOT NULL, decision text NOT NULL, body jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS conclusions (
    id text PRIMARY KEY, tenant text NOT NULL, incident_id text NOT NULL, version integer NOT NULL,
    origin text NOT NULL, source_report_id text, root_cause text NOT NULL, handling text NOT NULL,
    author text NOT NULL, reason text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(tenant,incident_id,version), FOREIGN KEY(tenant,incident_id) REFERENCES incidents(tenant,id)
);
