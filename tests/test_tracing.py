"""Tracing tests without a collector.

Spans are recorded with the OpenTelemetry ``InMemorySpanExporter``. The first
test follows one trace through the transactional outbox and RabbitMQ. The
second test proves that the same context crosses a real HTTP call between two
instrumented Flask processes.
"""
import json
from threading import Thread

import pytest
from flask import Flask, request
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from werkzeug.serving import make_server

from services.common import tracing
from services.common.http import Upstream
from services.items import consumer as items_consumer
from services.loans import publisher as loans_publisher

from .conftest import ITEMS_DSN
from .test_messaging import FakeChannel, FakeMethod, _make_loan


class FakeProperties:
    """The subset of ``pika.BasicProperties`` the consumer reads."""

    def __init__(self, properties):
        self.headers = properties.headers
        self.message_id = properties.message_id


@pytest.fixture(scope="module")
def trace_exporter():
    exporter = InMemorySpanExporter()
    tracing.setup("test-origin", exporter=exporter)
    yield exporter
    tracing._provider.force_flush()


@pytest.fixture
def exporter(trace_exporter):
    trace_exporter.clear()
    return trace_exporter


def _assert_same_trace(spans):
    trace_ids = {span.context.trace_id for span in spans}
    assert len(trace_ids) == 1


def test_trace_continues_from_outbox_through_rabbitmq(loans_conn, items_conn, exporter):
    tracer = tracing.tracer("test-origin")

    with tracer.start_as_current_span("checkout"):
        loan = _make_loan(loans_conn, items_conn)

    channel = FakeChannel()
    assert loans_publisher.publish_pending(loans_conn, channel, "lending.events") == 1
    message = channel.published[0]

    items_consumer.on_message(
        {"DATABASE_URL": ITEMS_DSN},
        channel,
        FakeMethod("loan.created", 1),
        FakeProperties(message["properties"]),
        json.dumps(loan).encode("utf-8"),
    )

    tracing._provider.force_flush()
    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert {"checkout", "publish loan.created", "process loan.created"} <= set(spans)

    root, producer, consumer = (
        spans["checkout"],
        spans["publish loan.created"],
        spans["process loan.created"],
    )
    _assert_same_trace([root, producer, consumer])
    assert root.parent is None
    assert producer.parent.span_id == root.context.span_id
    assert consumer.parent.span_id == producer.context.span_id
    assert message["properties"].headers["traceparent"].startswith(
        f"00-{root.context.trace_id:032x}-"
    )


def test_http_client_and_flask_server_share_trace(exporter):
    downstream = Flask("downstream")
    tracing.instrument_app(downstream, "downstream-service")
    seen = {}

    @downstream.get("/internal/ping")
    def ping():
        seen["traceparent"] = request.headers.get("traceparent")
        return {"status": "ok"}

    server = make_server("127.0.0.1", 0, downstream)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tracing.tracer("upstream-service").start_as_current_span("caller"):
            status, body = Upstream(
                "downstream", f"http://127.0.0.1:{server.server_port}", "token"
            ).call("GET", "/internal/ping")
    finally:
        server.shutdown()
        thread.join(timeout=5)

    assert status == 200 and body == {"status": "ok"}
    assert seen["traceparent"].startswith("00-")

    tracing._provider.force_flush()
    spans = {span.name: span for span in exporter.get_finished_spans()}
    caller = spans["caller"]
    client = spans[f"GET http://127.0.0.1:{server.server_port}/internal/ping"]
    server_span = spans["GET /internal/ping"]
    _assert_same_trace([caller, client, server_span])
    assert client.kind.name == "CLIENT"
    assert server_span.kind.name == "SERVER"
    assert client.parent.span_id == caller.context.span_id
    assert server_span.parent.span_id == client.context.span_id
