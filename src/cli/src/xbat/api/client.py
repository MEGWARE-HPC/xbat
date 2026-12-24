from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import requests

from .errors import AccessTokenError

DEFAULT_REQUEST_TIMEOUT = (5, 30)
DOWNLOAD_REQUEST_TIMEOUT = (5, 300)

MAX_IDS_PER_REQUEST = 100

RequestTimeout = tuple[float, float] | float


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
        self.base_url = base_url.rstrip("/")

        parsed = urlparse(self.base_url)

        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("An HTTP(S) base URL is required.")

        self.api_url = (f"{self.base_url}/api/{version.strip('/')}")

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
            headers["Authorization"] = (f"Bearer {self._get_access_token()}")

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
