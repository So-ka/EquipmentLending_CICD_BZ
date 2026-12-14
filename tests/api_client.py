"""A very small HTTP client for the test suite.

It routes public paths the same way nginx does, so the tests exercise the two
services over real HTTP without needing the nginx container.
"""
import json
import urllib.error
import urllib.request


class Response:
    def __init__(self, status, headers, data):
        self.status_code = status
        self.headers = headers
        self.data = data

    def get_json(self):
        return json.loads(self.data) if self.data else None

    @property
    def text(self):
        return self.data.decode("utf-8", "replace")


class Client:
    def __init__(self, items_url, loans_url):
        self.items_url = items_url.rstrip("/")
        self.loans_url = loans_url.rstrip("/")

    def _base(self, path):
        if path.startswith("/api/v1/loans") or path.startswith("/internal/loans"):
            return self.loans_url
        return self.items_url

    def request(self, method, path, json=None, data=None, content_type=None, headers=None):
        body = None
        request_headers = {"Accept": "application/json"}
        if json is not None:
            body = __import__("json").dumps(json).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        elif data is not None:
            body = data.encode("utf-8") if isinstance(data, str) else data
            if content_type:
                request_headers["Content-Type"] = content_type
        if headers:
            request_headers.update(headers)

        request = urllib.request.Request(
            self._base(path) + path, data=body, headers=request_headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return Response(response.status, dict(response.headers), response.read())
        except urllib.error.HTTPError as exc:
            return Response(exc.code, dict(exc.headers), exc.read())

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def put(self, path, **kwargs):
        return self.request("PUT", path, **kwargs)

    def patch(self, path, **kwargs):
        return self.request("PATCH", path, **kwargs)

    def delete(self, path, **kwargs):
        return self.request("DELETE", path, **kwargs)
