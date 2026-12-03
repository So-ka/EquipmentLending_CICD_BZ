"""Domain errors. Each carries the HTTP status the API maps it to.

The JSON envelope is the same one the monolith used, so clients do not notice
that the code now lives in two services.
"""


class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message, details=None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ValidationError(AppError):
    status = 400
    code = "validation_error"


class NotFoundError(AppError):
    status = 404
    code = "not_found"


class ConflictError(AppError):
    status = 409
    code = "conflict"


class UpstreamError(AppError):
    """A service we depend on is unreachable or answered unexpectedly.

    Failing closed is deliberate: availability must never silently claim that
    everything is free when the loans service is down.
    """

    status = 503
    code = "service_unavailable"
