"""OpenTelemetry tracing helpers.

The services export spans over OTLP/HTTP to Jaeger. Tracing is optional in
local development and in unit tests: when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is
empty, the SDK is not configured and the API returns no-op spans.

HTTP trace context is propagated with the W3C ``traceparent`` header. Loan
events carry the same header through RabbitMQ, so a browser write, the loans
API, the outbox publisher and the items consumer appear in one trace.
"""
from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

_provider = None


def setup(service_name, endpoint=None, exporter=None):
    """Configure the process-wide provider once.

    ``exporter`` exists for tests (e.g. ``InMemorySpanExporter``). In
    production the OTLP/HTTP exporter is used with ``endpoint`` such as
    ``http://jaeger:4318``.
    """
    global _provider
    if _provider is not None:
        return trace.get_tracer(service_name)
    if exporter is None and not endpoint:
        return trace.get_tracer(service_name)

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter is None:
        exporter = OTLPSpanExporter(endpoint=_traces_url(endpoint))
    # A short delay makes a trace visible in Jaeger almost immediately while
    # still batching span exports instead of one HTTP request per span.
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)
    _provider = provider
    return trace.get_tracer(service_name)


def tracer(name):
    return trace.get_tracer(name)


def inject_context(carrier=None):
    """Inject the current W3C context into a mutable carrier and return it."""
    carrier = carrier if carrier is not None else {}
    inject(carrier)
    return carrier


def extract_context(carrier):
    return extract(carrier or {})


def current_traceparent():
    """Serialize the active span context for storage in the outbox."""
    carrier = inject_context({})
    return carrier.get("traceparent")


def context_from_traceparent(traceparent):
    if not traceparent:
        return None
    return extract({"traceparent": traceparent})


def instrument_app(app, service_name):
    """Add a SERVER span around every Flask request.

    The span is created in ``before_request`` and ended in ``after_request``
    (or ``teardown_request`` for an exception), so the handler, outgoing HTTP
    calls and outbox writes all become children of the request span.
    """
    from flask import g, request

    app_tracer = trace.get_tracer(service_name)

    @app.before_request
    def _start_otel_span():
        carrier = {key.lower(): value for key, value in request.headers.items()}
        parent = extract(carrier)
        route = request.url_rule.rule if request.url_rule else request.path
        span = app_tracer.start_span(
            f"{request.method} {route}",
            context=parent,
            kind=SpanKind.SERVER,
            attributes={
                "service.name": service_name,
                "http.request.method": request.method,
                "http.route": route,
                "url.path": request.path,
                "url.query": request.query_string.decode("utf-8", "replace"),
                "url.scheme": request.scheme,
                "server.address": request.host,
                "client.address": request.remote_addr or "",
                "http.user_agent": request.user_agent.string,
            },
        )
        g._otel_server_span = span
        g._otel_server_token = context.attach(trace.set_span_in_context(span))

    @app.after_request
    def _end_otel_span(response):
        span = g.get("_otel_server_span")
        if span is not None:
            span_context = span.get_span_context()
            if span_context.is_valid:
                response.headers["X-Trace-Id"] = format(span_context.trace_id, "032x")
        _finish_span(response.status_code)
        return response

    @app.teardown_request
    def _end_otel_span_on_error(exc):
        _finish_span(None, exc)

    def _finish_span(status_code=None, exc=None):
        span = g.pop("_otel_server_span", None)
        token = g.pop("_otel_server_token", None)
        if span is not None:
            try:
                if status_code is not None:
                    span.set_attribute("http.response.status_code", status_code)
                    if status_code >= 500:
                        span.set_status(Status(StatusCode.ERROR))
                if exc is not None:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR))
            finally:
                span.end()
        if token is not None:
            try:
                context.detach(token)
            except Exception:  # pragma: no cover - only on a broken context
                pass


def _traces_url(endpoint):
    endpoint = endpoint.rstrip("/")
    if endpoint.endswith("/v1/traces"):
        return endpoint
    return f"{endpoint}/v1/traces"
