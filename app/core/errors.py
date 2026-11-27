from __future__ import annotations

from typing import Any


class AppError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str = "app_error",
        status_code: int = 400,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details


class NotFoundError(AppError):
    def __init__(self, resource: str, identifier: str) -> None:
        super().__init__(f"{resource} '{identifier}' not found", code="not_found", status_code=404)


class ConflictError(AppError):
    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message, code="conflict", status_code=409, details=details)


class ValidationError(AppError):
    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message, code="validation_error", status_code=422, details=details)


class InvalidStateError(AppError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="invalid_state", status_code=409)
