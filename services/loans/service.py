"""Loan business rules.

The overlap check is a PostgreSQL exclusion constraint (``loan_no_overlap``),
so two concurrent requests cannot both win. The friendly pre-check only exists
to return a useful ``conflicting_loan_id`` in the error details.
"""
import psycopg

from services.common.dates import check_range, parse_date
from services.common.errors import ConflictError, NotFoundError, ValidationError

_COLUMNS = "id, equipment_id, from_date, to_date, status"

# Arbitrary int4 namespace for per-equipment advisory locks. Loan creation and
# a history purge take the same lock, so the purge cannot race an insert.
_ADVISORY_NAMESPACE = 0x1EAF


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _loan(row):
    return {
        "id": row["id"],
        "equipment_id": row["equipment_id"],
        "from_date": _iso(row["from_date"]),
        "to_date": _iso(row["to_date"]),
        "status": row["status"],
    }


def get_loan(conn, loan_id):
    row = conn.execute(f"SELECT {_COLUMNS} FROM loan WHERE id = %s", (loan_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"Loan {loan_id} does not exist.", {"loan_id": loan_id})
    return _loan(row)


def list_loans(conn, equipment_id=None, status=None):
    if status is not None and status not in ("active", "cancelled"):
        raise ValidationError("'status' must be 'active' or 'cancelled'.", {"field": "status"})
    sql, params = f"SELECT {_COLUMNS} FROM loan WHERE 1=1", []
    if equipment_id is not None:
        sql += " AND equipment_id = %s"
        params.append(equipment_id)
    if status is not None:
        sql += " AND status = %s"
        params.append(status)
    rows = conn.execute(sql + " ORDER BY id", params).fetchall()
    return [_loan(row) for row in rows]


def _find_conflict(conn, equipment_id, from_d, to_d, exclude_loan_id=None):
    sql = (
        f"SELECT {_COLUMNS} FROM loan "
        "WHERE equipment_id = %s AND status = 'active' "
        "AND daterange(from_date, to_date, '[]') && daterange(%s, %s, '[]')"
    )
    params = [equipment_id, from_d, to_d]
    if exclude_loan_id is not None:
        sql += " AND id <> %s"
        params.append(exclude_loan_id)
    return conn.execute(sql + " ORDER BY id LIMIT 1", params).fetchone()


def _conflict_error(conflict, equipment_id):
    return ConflictError(
        f"Equipment {equipment_id} is already loaned from {_iso(conflict['from_date'])} to "
        f"{_iso(conflict['to_date'])} (loan {conflict['id']}).",
        {
            "conflicting_loan_id": conflict["id"],
            "from_date": _iso(conflict["from_date"]),
            "to_date": _iso(conflict["to_date"]),
        },
    )


def _lock_equipment(conn, equipment_id):
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (_ADVISORY_NAMESPACE, equipment_id))


def create_loan(conn, equipment_id, from_date, to_date, ensure_equipment=None):
    if isinstance(equipment_id, bool) or not isinstance(equipment_id, int):
        raise ValidationError("'equipment_id' must be an integer.", {"field": "equipment_id"})
    start, end = parse_date(from_date, "from_date"), parse_date(to_date, "to_date")
    check_range(start, end)
    if ensure_equipment is not None:
        ensure_equipment(equipment_id)
    with conn.transaction():
        _lock_equipment(conn, equipment_id)
        conflict = _find_conflict(conn, equipment_id, start, end)
        if conflict is not None:
            raise _conflict_error(conflict, equipment_id)
        try:
            with conn.transaction():  # savepoint: the constraint may reject the insert
                row = conn.execute(
                    "INSERT INTO loan (equipment_id, from_date, to_date, status) "
                    "VALUES (%s, %s, %s, 'active') RETURNING " + _COLUMNS,
                    (equipment_id, start, end),
                ).fetchone()
        except psycopg.errors.ExclusionViolation:
            conflict = _find_conflict(conn, equipment_id, start, end)
            if conflict is not None:
                raise _conflict_error(conflict, equipment_id) from None
            raise ConflictError(
                f"Equipment {equipment_id} is already loaned in that range.",
                {"equipment_id": equipment_id},
            ) from None
    return _loan(row)


def change_loan(conn, loan_id, fields):
    """Change dates of an *active* loan. Keys absent from ``fields`` are kept."""
    unknown = set(fields) - {"from_date", "to_date"}
    if unknown:
        raise ValidationError(f"Unknown field(s): {', '.join(sorted(unknown))}.", {"fields": sorted(unknown)})
    if not fields:
        raise ValidationError("Provide at least one of 'from_date' or 'to_date'.")
    with conn.transaction():
        loan = get_loan(conn, loan_id)
        if loan["status"] != "active":
            raise ConflictError(
                f"Loan {loan_id} is {loan['status']} and cannot be changed.", {"status": loan["status"]}
            )
        start = parse_date(fields.get("from_date", loan["from_date"]), "from_date")
        end = parse_date(fields.get("to_date", loan["to_date"]), "to_date")
        check_range(start, end)
        _lock_equipment(conn, loan["equipment_id"])
        conflict = _find_conflict(conn, loan["equipment_id"], start, end, exclude_loan_id=loan_id)
        if conflict is not None:
            raise _conflict_error(conflict, loan["equipment_id"])
        try:
            with conn.transaction():
                conn.execute(
                    "UPDATE loan SET from_date = %s, to_date = %s WHERE id = %s",
                    (start, end, loan_id),
                )
        except psycopg.errors.ExclusionViolation:
            conflict = _find_conflict(
                conn, loan["equipment_id"], start, end, exclude_loan_id=loan_id
            )
            if conflict is not None:
                raise _conflict_error(conflict, loan["equipment_id"]) from None
            raise ConflictError(
                f"Equipment {loan['equipment_id']} is already loaned in that range.",
                {"equipment_id": loan["equipment_id"]},
            ) from None
    return get_loan(conn, loan_id)


def cancel_loan(conn, loan_id):
    """Idempotent: cancelling an already-cancelled loan is a no-op."""
    get_loan(conn, loan_id)
    conn.execute("UPDATE loan SET status = 'cancelled' WHERE id = %s", (loan_id,))
    conn.commit()
    return get_loan(conn, loan_id)


# ------------------------------------------------------------ maintenance
def active_equipment_ids(conn, from_d, to_d):
    """Item ids with an active loan overlapping ``[from_d, to_d]``."""
    rows = conn.execute(
        "SELECT DISTINCT equipment_id FROM loan "
        "WHERE status = 'active' "
        "AND daterange(from_date, to_date, '[]') && daterange(%s, %s, '[]') "
        "ORDER BY equipment_id",
        (from_d, to_d),
    ).fetchall()
    return [row["equipment_id"] for row in rows]


def purge_equipment(conn, equipment_id):
    """Delete every loan of an item; refuse while any is still active."""
    with conn.transaction():
        _lock_equipment(conn, equipment_id)
        rows = conn.execute(
            "SELECT id FROM loan WHERE equipment_id = %s AND status = 'active' ORDER BY id",
            (equipment_id,),
        ).fetchall()
        if rows:
            raise ConflictError(
                f"Equipment {equipment_id} has active loans; cancel them first.",
                {"active_loan_ids": [row["id"] for row in rows]},
            )
        conn.execute("DELETE FROM loan WHERE equipment_id = %s", (equipment_id,))
