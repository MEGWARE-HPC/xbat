from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import requests

from .errors import AccessTokenError

DEFAULT_REQUEST_TIMEOUT = (5, 30)
DOWNLOAD_REQUEST_TIMEOUT = (5, 300)

RequestTimeout = tuple[float, float] | float


def normalize_base_url(base_url: str) -> str:
    """
    Validate and normalize the XBAT server base URL.

    API paths and OAuth paths are appended to this URL.
    """

    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("An HTTP(S) base URL is required.")

    normalized = base_url.strip().rstrip("/")

    try:
        parsed = urlparse(normalized)

        hostname = parsed.hostname
        port = parsed.port

    except ValueError as exc:
        raise ValueError(
            "Expected a valid HTTP(S) base URL with a valid port.") from exc

    if (parsed.scheme not in ("http", "https") or hostname is None
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or "?" in normalized
            or "#" in normalized
            or (port is not None and not 1 <= port <= 65535)):
        raise ValueError("Expected an HTTP(S) URL without credentials, "
                         "query or fragment, and with a valid port.")

    return normalized


class ApiClient:

    def __init__(
        self,
        base_url: str,
        version: str,
        access_token: str | None = None,
        *,
        verify_ssl: bool = True,
        session: requests.Session | None = None,
    ) -> None:

        self.base_url = normalize_base_url(base_url)

        api_version = version.strip("/")

        if not api_version or "?" in api_version or "#" in api_version:
            raise ValueError("A valid API version is required.")

        self.api_url = f"{self.base_url}/api/{api_version}"

        self.verify_ssl = verify_ssl

        self._access_token = access_token
        self._token_provider: Callable[[], str] | None = None

        self._session = (session
                         if session is not None else requests.Session())
        self._owns_session = session is None

    def set_token_provider(
        self,
        provider: Callable[[], str],
    ) -> None:
        self._token_provider = provider

    def set_access_token(self, access_token: str) -> None:
        self._access_token = access_token

    def clear_access_token(self) -> None:
        self._access_token = None

    def _get_access_token(self) -> str:
        if not self._access_token:
            if self._token_provider is None:
                raise AccessTokenError("No access token found.")

            self._access_token = self._token_provider()

        return self._access_token

    @property
    def access_token(self) -> str:
        return self._get_access_token()

    def request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        accept: str | None = "application/json",
        api: bool = True,
        timeout: RequestTimeout = DEFAULT_REQUEST_TIMEOUT,
        **kwargs: Any,
    ) -> requests.Response:

        headers = dict(kwargs.pop("headers", {}) or {})

        if accept and not any(key.lower() == "accept" for key in headers):
            headers["Accept"] = accept

        if authenticated:
            headers["Authorization"] = f"Bearer {self._get_access_token()}"

        base_url = self.api_url if api else self.base_url
        url = f"{base_url}/{path.lstrip('/')}"

        return self._session.request(
            method,
            url,
            headers=headers,
            verify=self.verify_ssl,
            timeout=timeout,
            **kwargs,
        )

    def close(self) -> None:
        if self._owns_session:
            self._session.close()
