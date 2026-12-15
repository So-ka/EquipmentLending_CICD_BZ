"""Outbox publisher: forwards committed loan events to RabbitMQ.

Run as its own single process (``python -m services.loans.publisher``), next to
the loans API. Events for one loan must reach the consumer in outbox order:
the projection applies create/change/cancel as last-writer-wins, so two
publisher instances could reorder them. ``FOR UPDATE SKIP LOCKED`` only stops a
concurrent transaction from claiming the same row; it does not provide global
ordering. Delivery is at-least-once: if the database commit after a confirmed
publish fails, the event is sent again and the items consumer's upserts make
that harmless.
"""
import json
import logging
import time

import pika
import psycopg
from opentelemetry import trace
from opentelemetry.trace import SpanKind
from psycopg.rows import dict_row

from services.common import db, tracing
from services.common.messaging import connect, declare_topology

from .app import SCHEMA_PATH, load_config

log = logging.getLogger("loans.publisher")
tracer = trace.get_tracer("equipment-lending-loans-publisher")


def publish_pending(conn, channel, exchange, batch=50):
    """Publish one batch of unpublished outbox rows; return how many were sent."""
    with conn.transaction():
        rows = conn.execute(
            "SELECT id, event_type, payload, traceparent FROM outbox_event "
            "WHERE published_at IS NULL ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED",
            (batch,),
        ).fetchall()
        for row in rows:
            body = json.dumps(row["payload"]).encode("utf-8")
            parent = tracing.context_from_traceparent(row["traceparent"])
            with tracer.start_as_current_span(
                f"publish {row['event_type']}",
                context=parent,
                kind=SpanKind.PRODUCER,
                attributes={
                    "service.name": "equipment-lending-loans-publisher",
                    "messaging.system": "rabbitmq",
                    "messaging.destination.name": exchange,
                    "messaging.operation": "publish",
                    "messaging.message.id": str(row["id"]),
                    "messaging.message.body.size": len(body),
                    "messaging.rabbitmq.destination.routing_key": row["event_type"],
                },
            ) as span:
                carrier = tracing.inject_context({})
                channel.basic_publish(
                    exchange=exchange,
                    routing_key=row["event_type"],
                    body=body,
                    properties=pika.BasicProperties(
                        delivery_mode=2,
                        content_type="application/json",
                        message_id=str(row["id"]),
                        type=row["event_type"],
                        headers=carrier,
                    ),
                    mandatory=True,
                )
                span.set_attribute("messaging.message.published", True)
                conn.execute(
                    "UPDATE outbox_event SET published_at = now() WHERE id = %s", (row["id"],)
                )
    return len(rows)


def main():  # pragma: no cover - long-running process
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    config = load_config()
    tracing.setup(config["OTEL_SERVICE_NAME"], config["OTEL_EXPORTER_OTLP_ENDPOINT"])
    db.wait_for_db(config["DATABASE_URL"])
    db.init_schema(config["DATABASE_URL"], SCHEMA_PATH)

    while True:
        try:
            connection = connect(config["RABBITMQ_URL"])
            channel = connection.channel()
            channel.confirm_delivery()
            declare_topology(channel, config["EVENTS_EXCHANGE"], config["EVENTS_QUEUE"])
            log.info("publishing to exchange %s", config["EVENTS_EXCHANGE"])
            with psycopg.connect(config["DATABASE_URL"], row_factory=dict_row) as conn:
                while True:
                    sent = publish_pending(conn, channel, config["EVENTS_EXCHANGE"])
                    if sent == 0:
                        # Pump Pika's I/O while idle: a plain sleep stops
                        # heartbeats, RabbitMQ drops the connection after the
                        # heartbeat timeout, and the next event is published
                        # twice (once on the dead socket, once after reconnect).
                        connection.process_data_events(time_limit=0.5)
                    else:
                        log.info("published %d event(s)", sent)
        except (pika.exceptions.AMQPError, psycopg.OperationalError) as exc:
            log.warning("connection lost (%s); retrying in 5s", exc)
            time.sleep(5)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":  # pragma: no cover
    main()
