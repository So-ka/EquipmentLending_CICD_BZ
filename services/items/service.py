"""Equipment business rules. No knowledge of how loans are stored."""
from services.common.dates import check_range, parse_date
from services.common.errors import NotFoundError, ValidationError

MAX_NAME = 100
MAX_DESCRIPTION = 500

_COLUMNS = "id, name, description"


def _equipment(row):
    return {"id": row["id"], "name": row["name"], "description": row["description"]}


def _clean_name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("'name' is required and must be a non-empty string.", {"field": "name"})
    value = value.strip()
    if len(value) > MAX_NAME:
        raise ValidationError(f"'name' must be at most {MAX_NAME} characters.", {"field": "name"})
    return value


def _clean_description(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError("'description' must be a string or null.", {"field": "description"})
    value = value.strip()
    if len(value) > MAX_DESCRIPTION:
        raise ValidationError(
            f"'description' must be at most {MAX_DESCRIPTION} characters.", {"field": "description"}
        )
    return value or None


def get_equipment(conn, equipment_id):
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM equipment WHERE id = %s", (equipment_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Equipment {equipment_id} does not exist.", {"equipment_id": equipment_id})
    return _equipment(row)


def list_equipment(conn, available_from=None, available_to=None, busy_ids_fn=None):
    """All equipment; if both dates are given, only items with no active loan
    overlapping that range. Giving just one of them is an error.

    ``busy_ids_fn`` is the only bridge to the availability source (the local
    projection in production). It is injected so the rule can be unit-tested
    without a database or HTTP.
    """
    if (available_from is None) != (available_to is None):
        raise ValidationError(
            "'available_from' and 'available_to' must be provided together.",
            {"fields": ["available_from", "available_to"]},
        )
    rows = conn.execute(f"SELECT {_COLUMNS} FROM equipment ORDER BY id").fetchall()
    items = [_equipment(row) for row in rows]
    if available_from is None:
        return items
    start = parse_date(available_from, "available_from")
    end = parse_date(available_to, "available_to")
    check_range(start, end)
    busy = set(busy_ids_fn(start, end)) if busy_ids_fn else set()
    return [item for item in items if item["id"] not in busy]


def create_equipment(conn, name, description=None):
    name, description = _clean_name(name), _clean_description(description)
    row = conn.execute(
        "INSERT INTO equipment (name, description) VALUES (%s, %s) RETURNING id",
        (name, description),
    ).fetchone()
    conn.commit()
    return get_equipment(conn, row["id"])


def update_equipment(conn, equipment_id, fields):
    """``fields`` holds only the keys the caller wants to change (PATCH semantics)."""
    get_equipment(conn, equipment_id)
    unknown = set(fields) - {"name", "description"}
    if unknown:
        raise ValidationError(f"Unknown field(s): {', '.join(sorted(unknown))}.", {"fields": sorted(unknown)})
    if not fields:
        raise ValidationError("Provide at least one of 'name' or 'description'.")
    sets, values = [], []
    if "name" in fields:
        sets.append("name = %s")
        values.append(_clean_name(fields["name"]))
    if "description" in fields:
        sets.append("description = %s")
        values.append(_clean_description(fields["description"]))
    conn.execute(f"UPDATE equipment SET {', '.join(sets)} WHERE id = %s", (*values, equipment_id))
    conn.commit()
    return get_equipment(conn, equipment_id)


def delete_equipment(conn, equipment_id, purge_fn=None):
    """Refuse while active loans exist; cancelled loans are history and are
    removed together with the equipment.

    ``purge_fn`` asks the loans service to remove that item's history. It is
    injected so the rule stays testable, and it runs before the rows are
    deleted so a failed purge leaves the item in place. The local projection
    rows are deleted in the same transaction as the equipment row.
    """
    get_equipment(conn, equipment_id)
    if purge_fn is not None:
        purge_fn(equipment_id)
    conn.execute("DELETE FROM busy_period WHERE equipment_id = %s", (equipment_id,))
    conn.execute("DELETE FROM equipment WHERE id = %s", (equipment_id,))
    conn.commit()
