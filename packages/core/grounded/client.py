"""Typed HTTP clients for the Grounded or Not verification API."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from .contracts import GroundedVerificationReport, GroundedVerificationRequest, validate_report


class GroundedAPIError(RuntimeError):
    """An HTTP error returned by the Grounded API."""

    def __init__(self, status_code: int, detail: object, request_id: str | None = None) -> None:
        self.status_code = status_code
        self.detail = detail
        self.request_id = request_id
        message = f"Grounded API returned HTTP {status_code}"
        if detail is not None:
            message += f": {detail}"
        if request_id:
            message += f" (request ID: {request_id})"
        super().__init__(message)


class GroundedProtocolError(RuntimeError):
    """The API response was not valid JSON matching the shared report contract."""


class GroundedTransportError(RuntimeError):
    """The HTTP client could not complete a request to the Grounded API."""


def _base_url(value: str) -> str:
    if not value.strip():
        raise ValueError("base_url must not be empty")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base_url must use http or https")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain a query string or fragment")
    path = parsed.path.rstrip("/") + "/"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _request_payload(request: GroundedVerificationRequest | Mapping[str, Any]) -> dict[str, Any]:
    model = GroundedVerificationRequest.model_validate(request)
    return model.model_dump(mode="json", exclude_none=True)


class GroundedClient:
    """Synchronous API client. Install with ``pip install 'grounded-or-not[sdk]'``."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        headers: Mapping[str, str] | None = None,
        transport: Any = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        try:
            import httpx
        except ImportError as error:
            raise RuntimeError("The SDK client requires httpx; install 'grounded-or-not[sdk]'.") from error
        self._base_url = _base_url(base_url)
        self._http = httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            headers=dict(headers or {}),
            transport=transport,
        )

    def verify(
        self, request: GroundedVerificationRequest | Mapping[str, Any]
    ) -> GroundedVerificationReport:
        """Verify one answer and validate the response against report schema v2."""
        try:
            response = self._http.post("v1/verify", json=_request_payload(request))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_report(response)

    def health_ready(self) -> dict[str, Any]:
        """Return the service readiness document; readiness does not imply production readiness."""
        try:
            response = self._http.get("health/ready")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        _raise_for_status(response)
        try:
            result = response.json()
        except ValueError as error:
            raise GroundedProtocolError("Grounded API returned invalid JSON from /health/ready") from error
        if not isinstance(result, dict):
            raise GroundedProtocolError("Grounded API readiness response must be a JSON object")
        return result

    def health_live(self) -> dict[str, str]:
        """Return the API process liveness document."""
        try:
            response = self._http.get("health/live")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_liveness(response)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GroundedClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _http_error_type() -> type[Exception]:
        import httpx

        return httpx.HTTPError


class AsyncGroundedClient:
    """Async API client with the same validation and error behavior as ``GroundedClient``."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        headers: Mapping[str, str] | None = None,
        transport: Any = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        try:
            import httpx
        except ImportError as error:
            raise RuntimeError("The SDK client requires httpx; install 'grounded-or-not[sdk]'.") from error
        self._base_url = _base_url(base_url)
        self._http = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers=dict(headers or {}),
            transport=transport,
        )

    async def verify(
        self, request: GroundedVerificationRequest | Mapping[str, Any]
    ) -> GroundedVerificationReport:
        try:
            response = await self._http.post("v1/verify", json=_request_payload(request))
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_report(response)

    async def health_ready(self) -> dict[str, Any]:
        try:
            response = await self._http.get("health/ready")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        _raise_for_status(response)
        try:
            result = response.json()
        except ValueError as error:
            raise GroundedProtocolError("Grounded API returned invalid JSON from /health/ready") from error
        if not isinstance(result, dict):
            raise GroundedProtocolError("Grounded API readiness response must be a JSON object")
        return result

    async def health_live(self) -> dict[str, str]:
        """Return the API process liveness document."""
        try:
            response = await self._http.get("health/live")
        except self._http_error_type() as error:
            raise GroundedTransportError(f"Grounded API request failed: {error}") from error
        return _parse_liveness(response)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncGroundedClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    @staticmethod
    def _http_error_type() -> type[Exception]:
        import httpx

        return httpx.HTTPError


def _raise_for_status(response: Any) -> None:
    if response.is_success:
        return
    try:
        body = response.json()
    except ValueError:
        body = None
    detail = body.get("detail") if isinstance(body, dict) else response.text or None
    raise GroundedAPIError(response.status_code, detail, response.headers.get("x-request-id"))


def _parse_report(response: Any) -> GroundedVerificationReport:
    _raise_for_status(response)
    try:
        body = response.json()
        return validate_report(body)
    except (ValueError, TypeError) as error:
        raise GroundedProtocolError(f"Grounded API returned an invalid verification report: {error}") from error


def _parse_liveness(response: Any) -> dict[str, str]:
    _raise_for_status(response)
    try:
        result = response.json()
    except ValueError as error:
        raise GroundedProtocolError("Grounded API returned invalid JSON from /health/live") from error
    if not isinstance(result, dict) or not isinstance(result.get("status"), str) or not isinstance(result.get("service"), str):
        raise GroundedProtocolError("Grounded API liveness response must contain string status and service fields")
    return {"status": result["status"], "service": result["service"]}
