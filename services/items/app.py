"""Items service HTTP app.

Public surface (behind nginx): ``/api/v1/equipment`` and ``/api/v1/health``.
Internal surface (never exposed by nginx): ``/internal/equipment/{id}`` and the
projection status endpoint.
"""
import os
from pathlib import Path

from flask import Blueprint, Flask, current_app, g, jsonify, request

from services.common import db, messaging, tracing, web

from . import clients, projection, service

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
api = Blueprint("items_api", __name__)

DEFAULT_DATABASE_URL = "postgresql://lending:lending@localhost:5432/items"
DEFAULT_LOANS_URL = "http://localhost:8001"


def load_config(overrides=None):
    config = {
        "DATABASE_URL": os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL),
        "LOANS_URL": os.environ.get("LOANS_URL", DEFAULT_LOANS_URL),
        "INTERNAL_TOKEN": os.environ.get("INTERNAL_TOKEN", "dev-internal-token"),
        "UPSTREAM_TIMEOUT": float(os.environ.get("UPSTREAM_TIMEOUT", "2")),
        "RABBITMQ_URL": os.environ.get("RABBITMQ_URL", messaging.DEFAULT_RABBITMQ_URL),
        "EVENTS_EXCHANGE": os.environ.get("EVENTS_EXCHANGE", messaging.DEFAULT_EXCHANGE),
        "EVENTS_QUEUE": os.environ.get("EVENTS_QUEUE", messaging.DEFAULT_QUEUE),
        "OTEL_SERVICE_NAME": os.environ.get("OTEL_SERVICE_NAME", "equipment-lending-items"),
        "OTEL_EXPORTER_OTLP_ENDPOINT": os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
    }
    config.update(overrides or {})
    return config


def create_app(overrides=None):
    app = Flask(__name__)
    app.config.update(load_config(overrides))
    app.json.sort_keys = False
    tracing.setup(app.config["OTEL_SERVICE_NAME"], app.config["OTEL_EXPORTER_OTLP_ENDPOINT"])
    tracing.instrument_app(app, app.config["OTEL_SERVICE_NAME"])

    db.wait_for_db(app.config["DATABASE_URL"])
    db.init_schema(app.config["DATABASE_URL"], SCHEMA_PATH)

    @app.before_request
    def _open_db():
        g.db = db.connect(app.config["DATABASE_URL"])

    @app.teardown_request
    def _close_db(exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.rollback()
            conn.close()

    web.register_error_handlers(app)
    app.register_blueprint(api)
    return app


def _health():
    g.db.execute("SELECT 1")
    return jsonify({"status": "ok"})


@api.get("/health")
@api.get("/api/v1/health")
def health():
    return _health()


# -------------------------------------------------------------- equipment
@api.get("/api/v1/equipment")
def equipment_list():
    # Availability is answered from the local projection, not by a synchronous
    # call to loans. The readiness check runs after date validation, and a cold
    # projection fails closed (503) rather than listing everything as free.
    def busy_ids(start, end):
        projection.ensure_ready(g.db)
        return projection.busy_equipment_ids(g.db, start, end)

    items = service.list_equipment(
        g.db,
        request.args.get("available_from"),
        request.args.get("available_to"),
        busy_ids_fn=busy_ids,
    )
    return jsonify({"items": items, "count": len(items)})


@api.post("/api/v1/equipment")
def equipment_create():
    data = web.json_body()
    web.reject_unknown(data, ("name", "description"))
    item = service.create_equipment(g.db, data.get("name"), data.get("description"))
    response = jsonify(item)
    response.status_code = 201
    response.headers["Location"] = f"/api/v1/equipment/{item['id']}"
    return response


@api.get("/api/v1/equipment/<int:equipment_id>")
def equipment_get(equipment_id):
    return jsonify(service.get_equipment(g.db, equipment_id))


@api.patch("/api/v1/equipment/<int:equipment_id>")
def equipment_update(equipment_id):
    return jsonify(service.update_equipment(g.db, equipment_id, web.json_body()))


@api.delete("/api/v1/equipment/<int:equipment_id>")
def equipment_delete(equipment_id):
    service.delete_equipment(
        g.db,
        equipment_id,
        purge_fn=lambda eid: clients.purge_loan_history(current_app.config, eid),
    )
    return "", 204


# --------------------------------------------------------------- internal
@api.get("/internal/equipment/<int:equipment_id>")
@web.internal_only
def internal_equipment(equipment_id):
    return jsonify(service.get_equipment(g.db, equipment_id))


@api.get("/internal/health/projection")
@web.internal_only
def internal_projection_health():
    return jsonify(projection.status(g.db))
