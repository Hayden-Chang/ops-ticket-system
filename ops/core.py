import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb


class OpsError(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def require(condition, code, message, status=409):
    if not condition:
        raise OpsError(code, message, status)


def utcnow():
    return datetime.now(timezone.utc)


def identifier():
    return str(uuid4())


def serial(value):
    return json.loads(json.dumps(value, default=lambda x: x.isoformat() if isinstance(x, datetime) else str(x)))


def digest(value):
    return hashlib.sha256(json.dumps(serial(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def jb(value):
    return Jsonb(serial(value))


def event(conn, tenant, incident_id, kind, body, actor="system"):
    seq = conn.execute(
        "UPDATE incidents SET event_seq=event_seq+1 WHERE tenant=%s AND id=%s RETURNING event_seq",
        (tenant, incident_id),
    ).fetchone()["event_seq"]
    return conn.execute(
        "INSERT INTO incident_events(tenant,incident_id,seq,kind,body,actor) VALUES (%s,%s,%s,%s,%s,%s) RETURNING seq",
        (tenant, incident_id, seq, kind, jb(body), actor),
    ).fetchone()["seq"]


def operation(conn, tenant, key, payload, action):
    """Serialize only identical operation keys; caller owns the short transaction."""
    require(isinstance(key, str) and 0 < len(key) <= 180, "INVALID_REQUEST_KEY", "Idempotency-Key is required", 400)
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops:" + tenant + ":" + key,))
    old = conn.execute("SELECT * FROM operation_receipts WHERE tenant=%s AND key=%s", (tenant, key)).fetchone()
    signature = digest(payload)
    if old:
        require(old["payload_hash"] == signature, "IDEMPOTENCY_CONFLICT", "This key was used for different input")
        return old["result"]
    result = serial(action())
    conn.execute(
        "INSERT INTO operation_receipts(tenant,key,payload_hash,result) VALUES (%s,%s,%s,%s)",
        (tenant, key, signature, jb(result)),
    )
    return result
