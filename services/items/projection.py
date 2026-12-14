"""Local read model of active loan periods.

The items service owns this projection. It is written by the RabbitMQ consumer
(``services/items/consumer.py``) and read by the availability endpoint. Events
are applied idempotently, so at-least-once delivery is safe.
"""
from datetime import datetime, timezone

from services.common.errors import UpstreamError


def _now():
    return datetime.now(timezone.utc).isoformat()


def _set_state(conn, key, value):
    conn.execute(
        "INSERT INTO projection_state (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, value),
    )


def ensure_ready(conn):
    """Fail closed on a cold start instead of claiming that everything is free."""
    row = conn.execute(
        "SELECT 1 FROM projection_state "
        "WHERE key IN ('last_sync_at', 'last_event_at') LIMIT 1"
    ).fetchone()
    if row is None:
        raise UpstreamError(
            "Availability is not ready yet: the loan projection has not been synchronised.",
            {"service": "items-projection"},
        )


def busy_equipment_ids(conn, start, end):
    """Equipment ids with an active loan overlapping the inclusive range."""
    rows = conn.execute(
        "SELECT DISTINCT equipment_id FROM busy_period "
        "WHERE daterange(from_date, to_date, '[]') && daterange(%s, %s, '[]') "
        "ORDER BY equipment_id",
        (start, end),
    ).fetchall()
    return [row["equipment_id"] for row in rows]


def apply_event(conn, event_type, payload):
    """Apply one loan event and commit it together with the projection state."""
    if event_type in ("loan.created", "loan.changed"):
        _upsert(conn, payload)
    elif event_type == "loan.cancelled":
        conn.execute("DELETE FROM busy_period WHERE loan_id = %s", (payload["id"],))
    elif event_type == "loan.purged":
        conn.execute(
            "DELETE FROM busy_period WHERE equipment_id = %s", (payload["equipment_id"],)
        )
    else:
        raise ValueError(f"Unknown loan event type: {event_type}")
    _set_state(conn, "last_event_at", _now())
    conn.commit()


def replace_snapshot(conn, periods):
    """Replace the projection with a full snapshot from the loans service."""
    with conn.transaction():
        conn.execute("DELETE FROM busy_period")
        for period in periods:
            _insert(conn, period)
        _set_state(conn, "last_sync_at", _now())


def status(conn):
    """Small diagnostic view used by the internal health endpoint."""
    state = {
        row["key"]: row["value"]
        for row in conn.execute("SELECT key, value FROM projection_state").fetchall()
    }
    count = conn.execute("SELECT count(*) AS n FROM busy_period").fetchone()["n"]
    return {"state": state, "busy_periods": count}


def _upsert(conn, payload):
    conn.execute(
        "INSERT INTO busy_period (loan_id, equipment_id, from_date, to_date) "
        "VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (loan_id) DO UPDATE SET "
        "equipment_id = EXCLUDED.equipment_id, "
        "from_date = EXCLUDED.from_date, "
        "to_date = EXCLUDED.to_date",
        (payload["id"], payload["equipment_id"], payload["from_date"], payload["to_date"]),
    )


def _insert(conn, period):
    conn.execute(
        "INSERT INTO busy_period (loan_id, equipment_id, from_date, to_date) "
        "VALUES (%s, %s, %s, %s) ON CONFLICT (loan_id) DO NOTHING",
        (
            period["loan_id"],
            period["equipment_id"],
            period["from_date"],
            period["to_date"],
        ),
    )
