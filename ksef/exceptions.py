from typing import Any


class KsefError(Exception):
    """Base exception for all KSeF-related errors."""

    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.error_code = error_code

    def __str__(self) -> str:
        if self.error_code:
            return f"[{self.error_code}] {self.message}"
        return self.message


class KsefAuthenticationError(KsefError):
    """Raised when KSeF rejects the credentials or denies access (HTTP 401/403)."""


class KsefValidationError(KsefError):
    """Raised when KSeF rejects a request as invalid (HTTP 400)."""


class KsefInvoiceRejectedError(KsefError):
    """Raised when KSeF processed an invoice and refused it."""


class KsefNetworkError(KsefError):
    """Raised when network-related errors occur."""


class KsefTimeoutError(KsefNetworkError):
    """Raised when a request or a wait for KSeF processing times out."""


class KsefServerError(KsefError):
    """Raised when KSeF returns an unexpected response."""


class KsefRateLimitError(KsefError):
    """Raised when the KSeF rate limit is exceeded (HTTP 429)."""
