"""PostgreSQL plumbing shared by the services.

Each service gets its own database and its own connection string. There is no
shared schema and no cross-database query.
"""
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


def connect(dsn):
    """Open one connection for the current request."""
    return psycopg.connect(dsn, row_factory=dict_row)


def wait_for_db(dsn, attempts=40, delay=1.0):
    """Compose starts Postgres and the service together; wait for readiness."""
    last_error = None
    for _ in range(attempts):
        try:
            with psycopg.connect(dsn, connect_timeout=3) as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.OperationalError as exc:  # pragma: no cover - timing dependent
            last_error = exc
            time.sleep(delay)
    raise RuntimeError("database did not become ready") from last_error


def init_schema(dsn, schema_path):
    """Apply the idempotent schema. Safe to run on every service start."""
    sql = Path(schema_path).read_text(encoding="utf-8")
    with psycopg.connect(dsn, autocommit=True) as conn:
        for statement in _statements(sql):
            conn.execute(statement)


def _statements(sql):
    """Split a schema file into statements (these files contain no procedures)."""
    for chunk in sql.split(";"):
        lines = [line for line in chunk.splitlines() if not line.strip().startswith("--")]
        statement = "\n".join(lines).strip()
        if statement:
            yield statement
