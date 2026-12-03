"""Internal calls from the loans service to the items service."""
from services.common.errors import NotFoundError, UpstreamError
from services.common.http import Upstream


def _client(app):
    return Upstream(
        "items",
        app.config["ITEMS_URL"],
        app.config["INTERNAL_TOKEN"],
        app.config["UPSTREAM_TIMEOUT"],
    )


def ensure_equipment(app, equipment_id):
    """Fail closed: a loan is never created for an item we cannot verify."""
    status, body = _client(app).call("GET", f"/internal/equipment/{equipment_id}")
    if status == 200 and isinstance(body, dict):
        return body
    if status == 404:
        raise NotFoundError(
            f"Equipment {equipment_id} does not exist.", {"equipment_id": equipment_id}
        )
    raise UpstreamError("The items service is unavailable.", {"service": "items"})
