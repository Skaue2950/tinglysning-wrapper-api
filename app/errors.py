"""Errors raised while talking to tinglysning.dk or resolving an address."""


class TinglysningError(Exception):
    """Base error for this service. ``code`` is a stable machine-readable id."""

    code = "error"
    status_code = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NotFoundError(TinglysningError):
    code = "not_found"
    status_code = 404


class AmbiguousAddress(TinglysningError):
    """Lookup cannot choose a single property without guessing a house."""

    code = "ambiguous_address"
    status_code = 409

    def __init__(self, message: str, candidates: list):
        super().__init__(message)
        self.candidates = candidates


class RateLimitError(TinglysningError):
    code = "rate_limited"
    status_code = 429


class UpstreamError(TinglysningError):
    code = "upstream_error"
    status_code = 502


class UpstreamTimeout(TinglysningError):
    """The upstream call did not answer before the client timeout."""

    code = "upstream_timeout"
    status_code = 504


class AltchaError(TinglysningError):
    code = "altcha_error"
    status_code = 502


class InvalidRequest(TinglysningError):
    code = "invalid_request"
    status_code = 422
