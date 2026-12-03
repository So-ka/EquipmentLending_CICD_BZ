"""Internal calls from the items service to the loans service."""
from services.common.errors import ConflictError, UpstreamError
from services.common.http import Upstream, error_details


def _client(app):
    return Upstream(
        "loans",
        app.config["LOANS_URL"],
        app.config["INTERNAL_TOKEN"],
        app.config["UPSTREAM_TIMEOUT"],
    )


def busy_equipment_ids(app, start, end):
    """Equipment booked by an active loan overlapping ``[start, end]``."""
    status, body = _client(app).call(
        "GET", f"/internal/loans/active-equipment?from={start.isoformat()}&to={end.isoformat()}"
    )
    if status != 200 or not isinstance(body, dict):
        raise UpstreamError("The loans service is unavailable.", {"service": "loans"})
    return set(body.get("equipment_ids") or [])


def purge_loan_history(app, equipment_id):
    """Delete every loan of this item, refusing while any loan is still active."""
    status, body = _client(app).call("DELETE", f"/internal/loans/by-equipment/{equipment_id}")
    if status == 204:
        return
    if status == 409:
        raise ConflictError(
            f"Equipment {equipment_id} has active loans; cancel them first.",
            error_details(body),
        )
    raise UpstreamError("The loans service is unavailable.", {"service": "loans"})
