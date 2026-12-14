"""Internal calls from the items service to the loans service.

Only *rare* operations use HTTP: purging an item's history when it is deleted,
and the one-shot snapshot that bootstraps the availability projection. Frequent
loan changes travel through RabbitMQ instead (see ``services/loans/publisher``
and ``services/items/consumer``).
"""
from services.common.errors import ConflictError, UpstreamError
from services.common.http import Upstream, error_details


def _client(config):
    return Upstream(
        "loans",
        config["LOANS_URL"],
        config["INTERNAL_TOKEN"],
        config["UPSTREAM_TIMEOUT"],
    )


def fetch_active_periods(config):
    """Snapshot of active loan periods for the projection bootstrap."""
    status, body = _client(config).call("GET", "/internal/loans/active-periods")
    if status != 200 or not isinstance(body, dict):
        raise UpstreamError("The loans service is unavailable.", {"service": "loans"})
    return body.get("items") or []


def purge_loan_history(config, equipment_id):
    """Delete every loan of this item, refusing while any loan is still active."""
    status, body = _client(config).call(
        "DELETE", f"/internal/loans/by-equipment/{equipment_id}"
    )
    if status == 204:
        return
    if status == 409:
        raise ConflictError(
            f"Equipment {equipment_id} has active loans; cancel them first.",
            error_details(body),
        )
    raise UpstreamError("The loans service is unavailable.", {"service": "loans"})
