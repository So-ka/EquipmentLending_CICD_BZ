"""RabbitMQ consumer that maintains the items service's availability projection.

Run as its own process (``python -m services.items.consumer``), next to the
items API. On start it declares the durable queue, takes a one-shot snapshot
from the loans service (a rare synchronous call), then applies ``loan.*``
events until the connection drops.
"""
import json
import logging
import time

import pika
import psycopg
from psycopg.rows import dict_row

from services.common import db
from services.common.errors import UpstreamError
from services.common.messaging import connect, declare_topology

from . import clients, projection
from .app import SCHEMA_PATH, load_config

log = logging.getLogger("items.consumer")


def sync_snapshot(config):
    """Replace the local projection with the current active loans."""
    periods = clients.fetch_active_periods(config)
    with psycopg.connect(config["DATABASE_URL"], row_factory=dict_row) as conn:
        projection.replace_snapshot(conn, periods)
    log.info("projection synchronised: %d active loan(s)", len(periods))


def on_message(config, channel, method, properties, body):
    """Apply one delivery; ack on success, drop poison, requeue transient errors."""
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("event body must be a JSON object")
        with psycopg.connect(config["DATABASE_URL"], row_factory=dict_row) as conn:
            projection.apply_event(conn, method.routing_key, payload)
    except (ValueError, KeyError, TypeError) as exc:
        log.error("dropping malformed event %s: %s", method.routing_key, exc)
        channel.basic_nack(method.delivery_tag, requeue=False)
    except Exception:
        log.exception("event %s failed; requeueing", method.routing_key)
        channel.basic_nack(method.delivery_tag, requeue=True)
    else:
        channel.basic_ack(method.delivery_tag)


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
            declare_topology(channel, config["EVENTS_EXCHANGE"], config["EVENTS_QUEUE"])
            sync_snapshot(config)
            channel.basic_qos(prefetch_count=10)
            channel.basic_consume(
                queue=config["EVENTS_QUEUE"],
                on_message_callback=lambda ch, method, props, body: on_message(
                    config, ch, method, props, body
                ),
                auto_ack=False,
            )
            log.info("consuming %s from %s", config["EVENTS_QUEUE"], config["EVENTS_EXCHANGE"])
            channel.start_consuming()
        except UpstreamError as exc:
            log.warning("loans service unavailable (%s); retrying in 5s", exc.message)
            time.sleep(5)
        except (pika.exceptions.AMQPError, psycopg.OperationalError) as exc:
            log.warning("connection lost (%s); retrying in 5s", exc)
            time.sleep(5)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":  # pragma: no cover
    main()
