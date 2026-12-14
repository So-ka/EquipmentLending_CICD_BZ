"""Minimal internal HTTP client (stdlib only, short timeouts, fail closed)."""
import json
import urllib.error
import urllib.request

from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from . import tracing
from .errors import UpstreamError

_tracer = trace.get_tracer("equipment-lending-http-client")


class Upstream:
    def __init__(self, name, base_url, token, timeout=2.0):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(self, method, path, payload=None):
        """Return ``(status, parsed_json)`` for any HTTP answer.

        Connection-level failures become ``UpstreamError`` (503). HTTP error
        statuses are returned so the caller can map 404/409 precisely.
        """
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json", "X-Internal-Token": self.token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        url = self.base_url + path
        with _tracer.start_as_current_span(
            f"{method} {url}",
            kind=SpanKind.CLIENT,
            attributes={
                "http.request.method": method,
                "url.full": url,
                "server.address": self.name,
                "peer.service": self.name,
            },
        ) as span:
            tracing.inject_context(headers)
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    span.set_attribute("http.response.status_code", response.status)
                    return response.status, _decode(response.read())
            except urllib.error.HTTPError as exc:
                span.set_attribute("http.response.status_code", exc.code)
                if exc.code >= 500:
                    span.set_status(Status(StatusCode.ERROR))
                return exc.code, _decode(exc.read())
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR))
                raise UpstreamError(
                    f"The {self.name} service is unavailable.", {"service": self.name}
                ) from exc


def _decode(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None


def error_details(body):
    """Extract the ``details`` object from an error envelope, if present."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("details"), dict):
            return error["details"]
    return {}
