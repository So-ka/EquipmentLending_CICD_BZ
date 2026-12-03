"""Minimal internal HTTP client (stdlib only, short timeouts, fail closed)."""
import json
import urllib.error
import urllib.request

from .errors import UpstreamError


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
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, _decode(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, _decode(exc.read())
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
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
