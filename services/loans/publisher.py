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
from psycopg.rows import dict_row

from services.common import db
from services.common.messaging import connect, declare_topology

from .app import SCHEMA_PATH, load_config

log = logging.getLogger("loans.publisher")


def publish_pending(conn, channel, exchange, batch=50):
    """Publish one batch of unpublished outbox rows; return how many were sent."""
    with conn.transaction():
        rows = conn.execute(
            "SELECT id, event_type, payload FROM outbox_event "
            "WHERE published_at IS NULL ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED",
            (batch,),
        ).fetchall()
        for row in rows:
            channel.basic_publish(
                exchange=exchange,
                routing_key=row["event_type"],
                body=json.dumps(row["payload"]).encode("utf-8"),
                properties=pika.BasicProperties(
                    delivery_mode=2,
                    content_type="application/json",
                    message_id=str(row["id"]),
                    type=row["event_type"],
                ),
                mandatory=True,
            )
            conn.execute(
                "UPDATE outbox_event SET published_at = now() WHERE id = %s", (row["id"],)
            )
    return len(rows)


def main():  # pragma: no cover - long-running process
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    config = load_config()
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
                        time.sleep(0.5)
                    else:
                        log.info("published %d event(s)", sent)
        except (pika.exceptions.AMQPError, psycopg.OperationalError) as exc:
            log.warning("connection lost (%s); retrying in 5s", exc)
            time.sleep(5)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":  # pragma: no cover
    main()
