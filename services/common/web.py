"""HTTP helpers: the error envelope, request parsing, and the internal guard."""
from functools import wraps

from flask import current_app, jsonify, request

from .errors import AppError, ValidationError

__all__ = [
    "error_response",
    "register_error_handlers",
    "json_body",
    "reject_unknown",
    "int_arg",
    "internal_only",
]


def error_response(status, code, message, details=None):
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return jsonify(body), status


def register_error_handlers(app):
    """Every route in these services is JSON, including routing errors."""

    @app.errorhandler(AppError)
    def _app_error(exc):
        return error_response(exc.status, exc.code, exc.message, exc.details)

    @app.errorhandler(404)
    def _not_found(exc):
        return error_response(404, "not_found", "No such resource.")

    @app.errorhandler(405)
    def _method_not_allowed(exc):
        body, status = error_response(
            405, "method_not_allowed", "Method not allowed for this resource."
        )
        if exc.valid_methods:
            body.headers["Allow"] = ", ".join(sorted(exc.valid_methods))
        return body, status

    @app.errorhandler(Exception)
    def _unexpected(exc):
        app.logger.exception("Unhandled error")
        return error_response(500, "internal_error", "Unexpected server error.")


def json_body():
    if not request.is_json:
        raise _unsupported()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object.")
    return data


def _unsupported():
    exc = AppError("Content-Type must be application/json.")
    exc.status, exc.code = 415, "unsupported_media_type"
    return exc


def reject_unknown(data, allowed):
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise ValidationError(f"Unknown field(s): {', '.join(unknown)}.", {"fields": unknown})


def int_arg(name):
    raw = request.args.get(name)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"'{name}' must be an integer.", {"field": name}) from None


def internal_only(view):
    """Reject calls to /internal/* that do not carry the service token.

    nginx blocks the prefix from the outside; this is defence in depth for
    someone who reaches a service container directly on the Docker network.
    """

    @wraps(view)
    def wrapper(*args, **kwargs):
        expected = current_app.config["INTERNAL_TOKEN"]
        if expected and request.headers.get("X-Internal-Token") != expected:
            return error_response(404, "not_found", "No such resource.")
        return view(*args, **kwargs)

    return wrapper
