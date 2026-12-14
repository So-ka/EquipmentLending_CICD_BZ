"""Test fixtures: two real services over HTTP, each with its own database.

PostgreSQL is required because the double-booking rule is a PostgreSQL
exclusion constraint. The RabbitMQ hop is simulated in-process: after every
request the test client drains the loans outbox into the items projection with
the same ``apply_event`` function the consumer uses. Run the suite with:

    docker compose run --rm --build tests

or, for a local .venv:

    docker compose up -d test-db
    .venv\\Scripts\\python -m pytest
"""
import os
import threading

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from werkzeug.serving import WSGIRequestHandler, make_server

from services.items import projection as items_projection
from services.items.app import create_app as create_items_app
from services.loans.app import create_app as create_loans_app

from .api_client import Client

ITEMS_DSN = os.environ.get(
    "ITEMS_DATABASE_URL", "postgresql://lending:lending@localhost:55432/items_test"
)
LOANS_DSN = os.environ.get(
    "LOANS_DATABASE_URL", "postgresql://lending:lending@localhost:55432/loans_test"
)
INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "test-internal-token")


class QuietHandler(WSGIRequestHandler):
    def log(self, type, message, *args):
        pass


def _ensure_database(dsn):
    params = conninfo_to_dict(dsn)
    dbname = params.get("dbname", "postgres")
    admin_dsn = make_conninfo(**{**params, "dbname": "postgres"})
    try:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=3) as conn:
            exists = conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)
            ).fetchone()
            if not exists:
                conn.execute(f'CREATE DATABASE "{dbname}"')
    except psycopg.OperationalError as exc:
        pytest.exit(
            "PostgreSQL is not reachable. Start it with "
            "`docker compose up -d test-db` (or set ITEMS_DATABASE_URL and "
            f"LOANS_DATABASE_URL).\n\n{exc}",
            returncode=1,
        )


def drain_outbox():
    """Simulate the RabbitMQ hop: move unpublished outbox rows into the projection."""
    with psycopg.connect(LOANS_DSN, row_factory=dict_row) as loans_conn, psycopg.connect(
        ITEMS_DSN, row_factory=dict_row
    ) as items_conn:
        rows = loans_conn.execute(
            "SELECT id, event_type, payload FROM outbox_event "
            "WHERE published_at IS NULL ORDER BY id"
        ).fetchall()
        for row in rows:
            items_projection.apply_event(items_conn, row["event_type"], row["payload"])
            loans_conn.execute(
                "UPDATE outbox_event SET published_at = now() WHERE id = %s", (row["id"],)
            )
        loans_conn.commit()


class ProjectingClient(Client):
    """HTTP client that drains the outbox after each request, as the broker would."""

    def request(self, *args, **kwargs):
        response = super().request(*args, **kwargs)
        drain_outbox()
        return response


@pytest.fixture(scope="session")
def stack():
    _ensure_database(ITEMS_DSN)
    _ensure_database(LOANS_DSN)

    items_app = create_items_app(
        {
            "DATABASE_URL": ITEMS_DSN,
            "LOANS_URL": "http://127.0.0.1:1",
            "INTERNAL_TOKEN": INTERNAL_TOKEN,
        }
    )
    loans_app = create_loans_app(
        {
            "DATABASE_URL": LOANS_DSN,
            "ITEMS_URL": "http://127.0.0.1:1",
            "INTERNAL_TOKEN": INTERNAL_TOKEN,
        }
    )

    items_server = make_server("127.0.0.1", 0, items_app, threaded=True, request_handler=QuietHandler)
    loans_server = make_server("127.0.0.1", 0, loans_app, threaded=True, request_handler=QuietHandler)

    items_url = f"http://127.0.0.1:{items_server.server_port}"
    loans_url = f"http://127.0.0.1:{loans_server.server_port}"
    items_app.config["LOANS_URL"] = loans_url
    loans_app.config["ITEMS_URL"] = items_url

    threads = [
        threading.Thread(target=server.serve_forever, daemon=True)
        for server in (items_server, loans_server)
    ]
    for thread in threads:
        thread.start()

    yield type(
        "Stack",
        (),
        {
            "items": items_url,
            "loans": loans_url,
            "items_app": items_app,
            "loans_app": loans_app,
            "client": ProjectingClient(items_url, loans_url),
        },
    )

    for server in (items_server, loans_server):
        server.shutdown()


@pytest.fixture(autouse=True)
def clean_databases(stack):
    with psycopg.connect(ITEMS_DSN) as conn:
        conn.execute("TRUNCATE equipment, busy_period, projection_state RESTART IDENTITY CASCADE")
    with psycopg.connect(LOANS_DSN) as conn:
        conn.execute("TRUNCATE loan, outbox_event RESTART IDENTITY CASCADE")
    yield


@pytest.fixture
def client(stack):
    return stack.client


@pytest.fixture
def items_conn():
    conn = psycopg.connect(ITEMS_DSN, row_factory=dict_row)
    yield conn
    conn.close()


@pytest.fixture
def loans_conn():
    conn = psycopg.connect(LOANS_DSN, row_factory=dict_row)
    yield conn
    conn.close()


@pytest.fixture
def projector(client):
    return client.post("/api/v1/equipment", json={"name": "Projector"}).get_json()
