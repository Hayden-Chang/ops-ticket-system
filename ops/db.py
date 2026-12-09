import os
import re
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from ops.core import OpsError


class Database:
    def __init__(self, url=None, schema=None, connections=12, statement_ms=5000):
        self.url = url or os.environ["OPS_DATABASE_URL"]
        self.schema = schema or os.getenv("OPS_DB_SCHEMA", "ops")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", self.schema):
            raise ValueError("Invalid OPS_DB_SCHEMA")
        self.slots = BoundedSemaphore(connections)
        self.statement_ms = statement_ms

    @contextmanager
    def transaction(self):
        if not self.slots.acquire(timeout=1):
            raise OpsError("DATABASE_BUSY", "Database concurrency budget exhausted", 503)
        try:
            with psycopg.connect(self.url, row_factory=dict_row, connect_timeout=3) as conn:
                conn.execute(sql.SQL("SET LOCAL search_path TO {}, public").format(sql.Identifier(self.schema)))
                conn.execute("SELECT set_config('statement_timeout',%s,true)", (str(self.statement_ms),))
                conn.execute("SELECT set_config('lock_timeout','1000',true)")
                yield conn
        finally:
            self.slots.release()

    def initialize(self):
        with self.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops-schema:" + self.schema,))
            conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            conn.execute(Path(__file__).with_name("schema.sql").read_text())

    def healthy(self):
        with self.transaction() as conn:
            return conn.execute("SELECT 1 AS ok").fetchone()["ok"] == 1
