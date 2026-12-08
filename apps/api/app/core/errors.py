from typing import Any


class AppError(Exception):
    """An expected error with an HTTP status and a stable machine-readable code."""

    def __init__(self, status_code: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def not_found(what: str) -> AppError:
    return AppError(404, "NOT_FOUND", f"{what} not found")


def bad_request(message: str, details: Any = None) -> AppError:
    return AppError(400, "BAD_REQUEST", message, details)


def forbidden(message: str = "You do not have permission to perform this action") -> AppError:
    return AppError(403, "FORBIDDEN", message)


def conflict(message: str) -> AppError:
    return AppError(409, "CONFLICT", message)


def unavailable(code: str, message: str, retry_after: int) -> AppError:
    return AppError(503, code, message, {"retryAfter": retry_after})
