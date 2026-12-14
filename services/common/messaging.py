"""RabbitMQ topology and connection helpers.

One durable topic exchange carries the loan lifecycle events. The items
service owns one durable queue bound to ``loan.*``; it is the only consumer.
Both the publisher and the consumer declare the same topology so a message is
never dropped just because the consumer is not running yet.
"""
import pika

DEFAULT_RABBITMQ_URL = "amqp://lending:lending@localhost:5672/%2F"
DEFAULT_EXCHANGE = "lending.events"
DEFAULT_QUEUE = "items.loan-events"
LOAN_ROUTING_KEY = "loan.*"


def connect(url, heartbeat=30):  # pragma: no cover - needs a broker
    params = pika.URLParameters(url)
    params.heartbeat = heartbeat
    params.blocked_connection_timeout = 30
    return pika.BlockingConnection(params)


def declare_topology(channel, exchange=DEFAULT_EXCHANGE, queue=DEFAULT_QUEUE):
    """Idempotently declare the exchange, the queue and the binding."""
    channel.exchange_declare(exchange=exchange, exchange_type="topic", durable=True)
    channel.queue_declare(queue=queue, durable=True)
    channel.queue_bind(queue=queue, exchange=exchange, routing_key=LOAN_ROUTING_KEY)
