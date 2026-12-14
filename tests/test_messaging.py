"""Tests for the RabbitMQ boundary without a broker.

The publisher and the consumer callback are exercised against real PostgreSQL
with fake channels. The real broker hop is covered end-to-end by
``scripts/smoke.py`` against the Docker Compose stack.
"""
import json
from datetime import date

import pytest

from services.common import messaging
from services.items import consumer as items_consumer
from services.items import projection as items_projection
from services.items import service as items
from services.loans import publisher as loans_publisher
from services.loans import service as loans

from .conftest import ITEMS_DSN


class FakeChannel:
    def __init__(self, fail=False):
        self.published = []
        self.declared = []
        self.acked = []
        self.nacked = []
        self.fail = fail

    def exchange_declare(self, **kwargs):
        self.declared.append(("exchange", kwargs))

    def queue_declare(self, **kwargs):
        self.declared.append(("queue", kwargs))

    def queue_bind(self, **kwargs):
        self.declared.append(("bind", kwargs))

    def basic_publish(self, **kwargs):
        if self.fail:
            raise RuntimeError("broker down")
        self.published.append(kwargs)

    def basic_ack(self, delivery_tag):
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag, requeue=True):
        self.nacked.append((delivery_tag, requeue))


class FakeMethod:
    def __init__(self, routing_key, delivery_tag=1):
        self.routing_key = routing_key
        self.delivery_tag = delivery_tag


def _make_loan(loans_conn, items_conn):
    equipment = items.create_equipment(items_conn, "Camera")["id"]
    return loans.create_loan(loans_conn, equipment, "2026-11-01", "2026-11-05")


def test_declare_topology_is_durable_and_binds_loan_events():
    channel = FakeChannel()
    messaging.declare_topology(channel, "lending.events", "items.loan-events")
    assert channel.declared == [
        ("exchange", {"exchange": "lending.events", "exchange_type": "topic", "durable": True}),
        ("queue", {"queue": "items.loan-events", "durable": True}),
        (
            "bind",
            {"queue": "items.loan-events", "exchange": "lending.events", "routing_key": "loan.*"},
        ),
    ]


def test_publish_pending_sends_outbox_rows_and_marks_them(loans_conn, items_conn):
    loan = _make_loan(loans_conn, items_conn)
    channel = FakeChannel()
    assert loans_publisher.publish_pending(loans_conn, channel, "lending.events") == 1
    assert len(channel.published) == 1
    message = channel.published[0]
    assert message["exchange"] == "lending.events"
    assert message["routing_key"] == "loan.created"
    assert message["mandatory"] is True
    assert json.loads(message["body"]) == loan
    assert message["properties"].delivery_mode == 2
    assert message["properties"].message_id == "1"
    published = loans_conn.execute("SELECT published_at FROM outbox_event").fetchone()
    assert published["published_at"] is not None
    assert loans_publisher.publish_pending(loans_conn, channel, "lending.events") == 0
    assert len(channel.published) == 1


def test_publish_pending_rolls_back_when_broker_fails(loans_conn, items_conn):
    _make_loan(loans_conn, items_conn)
    with pytest.raises(RuntimeError):
        loans_publisher.publish_pending(loans_conn, FakeChannel(fail=True), "lending.events")
    row = loans_conn.execute("SELECT published_at FROM outbox_event").fetchone()
    assert row["published_at"] is None


def test_consumer_on_message_applies_event_and_acks(loans_conn, items_conn):
    loan = _make_loan(loans_conn, items_conn)
    channel = FakeChannel()
    items_consumer.on_message(
        {"DATABASE_URL": ITEMS_DSN},
        channel,
        FakeMethod("loan.created", 1),
        None,
        json.dumps(loan).encode("utf-8"),
    )
    assert channel.acked == [1] and channel.nacked == []
    assert items_conn.execute("SELECT count(*) AS n FROM busy_period").fetchone()["n"] == 1


def test_consumer_drops_malformed_event():
    channel = FakeChannel()
    items_consumer.on_message(
        {"DATABASE_URL": ITEMS_DSN},
        channel,
        FakeMethod("loan.created", 7),
        None,
        b"not json",
    )
    assert channel.nacked == [(7, False)] and channel.acked == []


def test_consumer_requeues_on_database_error(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(items_consumer.projection, "apply_event", boom)
    channel = FakeChannel()
    items_consumer.on_message(
        {"DATABASE_URL": ITEMS_DSN},
        channel,
        FakeMethod("loan.created", 9),
        None,
        b'{"id": 1}',
    )
    assert channel.nacked == [(9, True)] and channel.acked == []


def test_consumer_sync_snapshot_replaces_projection(items_conn, monkeypatch):
    periods = [
        {
            "loan_id": 5,
            "equipment_id": 2,
            "from_date": "2026-11-01",
            "to_date": "2026-11-03",
        }
    ]
    monkeypatch.setattr(items_consumer.clients, "fetch_active_periods", lambda config: periods)
    items_consumer.sync_snapshot({"DATABASE_URL": ITEMS_DSN})
    items_projection.ensure_ready(items_conn)
    assert items_projection.busy_equipment_ids(
        items_conn, date(2026, 11, 2), date(2026, 11, 2)
    ) == [2]
