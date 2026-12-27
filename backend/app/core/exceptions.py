"""Domain and application exception types."""


class AppError(Exception):
    """Base application error carrying an HTTP-friendly status code.

    ``code`` is an optional machine-readable reason; the handler adds it to the body only when
    set, so ordinary errors stay ``{"detail": message}``.
    """

    def __init__(
        self, message: str, status_code: int = 400, *, code: str | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class NotFoundError(AppError):
    """Raised when a requested entity does not exist."""

    def __init__(self, message: str = "Resource not found") -> None:
        super().__init__(message, status_code=404)


class ConflictError(AppError):
    """Raised on uniqueness, concurrency, or state transition conflicts."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message, status_code=409, code=code)


class ValidationDomainError(AppError):
    """Raised when a business rule validation fails."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message, status_code=422, code=code)


class ForbiddenError(AppError):
    """Raised when the current user lacks permission for an action."""

    def __init__(
        self, message: str = "Insufficient permissions", *, code: str | None = None
    ) -> None:
        super().__init__(message, status_code=403, code=code)


class UnauthorizedError(AppError):
    """Raised when authentication is missing or invalid."""

    def __init__(
        self, message: str = "Authentication required", *, code: str | None = None
    ) -> None:
        super().__init__(message, status_code=401, code=code)
