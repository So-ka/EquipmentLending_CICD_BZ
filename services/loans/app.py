"""Loans service HTTP app.

Public surface (behind nginx): ``/api/v1/loans`` and ``/api/v1/health``.
Internal surface (never exposed by nginx): the active-period snapshot used to
bootstrap the items projection and the per-equipment history purge used when an
item is deleted.
"""
import os
from pathlib import Path

from flask import Blueprint, Flask, current_app, g, jsonify, request

from services.common import db, messaging, tracing, web

from . import clients, service

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
api = Blueprint("loans_api", __name__)

DEFAULT_DATABASE_URL = "postgresql://lending:lending@localhost:5432/loans"
DEFAULT_ITEMS_URL = "http://localhost:8000"


def load_config(overrides=None):
    config = {
        "DATABASE_URL": os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL),
        "ITEMS_URL": os.environ.get("ITEMS_URL", DEFAULT_ITEMS_URL),
        "INTERNAL_TOKEN": os.environ.get("INTERNAL_TOKEN", "dev-internal-token"),
        "UPSTREAM_TIMEOUT": float(os.environ.get("UPSTREAM_TIMEOUT", "2")),
        "RABBITMQ_URL": os.environ.get("RABBITMQ_URL", messaging.DEFAULT_RABBITMQ_URL),
        "EVENTS_EXCHANGE": os.environ.get("EVENTS_EXCHANGE", messaging.DEFAULT_EXCHANGE),
        "EVENTS_QUEUE": os.environ.get("EVENTS_QUEUE", messaging.DEFAULT_QUEUE),
        "OTEL_SERVICE_NAME": os.environ.get("OTEL_SERVICE_NAME", "equipment-lending-loans"),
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


@api.get("/health")
@api.get("/api/v1/health")
def health():
    g.db.execute("SELECT 1")
    return jsonify({"status": "ok"})


# ------------------------------------------------------------------ loans
@api.get("/api/v1/loans")
def loans_list():
    items = service.list_loans(g.db, web.int_arg("equipment_id"), request.args.get("status"))
    return jsonify({"items": items, "count": len(items)})


@api.post("/api/v1/loans")
def loans_create():
    data = web.json_body()
    web.reject_unknown(data, ("equipment_id", "from_date", "to_date"))
    loan = service.create_loan(
        g.db,
        data.get("equipment_id"),
        data.get("from_date"),
        data.get("to_date"),
        ensure_equipment=lambda eid: clients.ensure_equipment(current_app, eid),
    )
    response = jsonify(loan)
    response.status_code = 201
    response.headers["Location"] = f"/api/v1/loans/{loan['id']}"
    return response


@api.get("/api/v1/loans/<int:loan_id>")
def loans_get(loan_id):
    return jsonify(service.get_loan(g.db, loan_id))


@api.patch("/api/v1/loans/<int:loan_id>")
def loans_change(loan_id):
    return jsonify(service.change_loan(g.db, loan_id, web.json_body()))


@api.post("/api/v1/loans/<int:loan_id>/cancel")
def loans_cancel(loan_id):
    return jsonify(service.cancel_loan(g.db, loan_id))


# --------------------------------------------------------------- internal
@api.get("/internal/loans/active-periods")
@web.internal_only
def internal_active_periods():
    """Snapshot for the items read model; called once when its consumer starts."""
    return jsonify({"items": service.active_periods(g.db)})


@api.delete("/internal/loans/by-equipment/<int:equipment_id>")
@web.internal_only
def internal_purge_equipment(equipment_id):
    service.purge_equipment(g.db, equipment_id)
    return "", 204
