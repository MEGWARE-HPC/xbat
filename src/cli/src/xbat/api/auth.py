import http
import os

import keyring
from keyring.errors import KeyringError

from .client import ApiClient, DEFAULT_REQUEST_TIMEOUT
from .errors import AccessTokenError


class AuthService:

    def __init__(
        self,
        client: ApiClient,
        instance_label: str,
    ) -> None:
        self.client = client
        self.instance_label = instance_label

        self.keyring_system = "xbat_cli"

        self.client.set_token_provider(self._load_access_token)

    def _load_access_token(self) -> str:
        access_token = os.getenv("XBAT_ACCESS_TOKEN")

        if not access_token:
            try:
                access_token = keyring.get_password(
                    self.keyring_system,
                    self.instance_label,
                )
            except KeyringError:
                pass

        if not access_token:
            raise AccessTokenError("No access token found.")

        return access_token

    def authorize(
        self,
        user: str,
        password: str,
        update_keystore: bool,
    ) -> str:

        headers = {"Content-Type": "application/x-www-form-urlencoded"}

        data = {
            "grant_type": "password",
            "username": user,
            "password": password,
            "client_id": user,
        }

        response = self.client.request(
            "POST",
            "oauth/token",
            api=False,
            authenticated=False,
            headers=headers,
            data=data,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )

        if response.status_code == http.HTTPStatus.UNAUTHORIZED:
            raise AccessTokenError(
                "Invalid credentials provided.",
                False,
            )

        response.raise_for_status()

        try:
            access_token = response.json()["access_token"]

            if not isinstance(access_token, str) or not access_token:
                raise ValueError("Invalid access token.")

        except (KeyError, TypeError, ValueError) as exc:
            raise AccessTokenError(
                "Authentication response did not contain "
                "a valid access token.",
                False,
            ) from exc

        if update_keystore:
            try:
                keyring.set_password(
                    self.keyring_system,
                    self.instance_label,
                    access_token,
                )
            except KeyringError as exc:
                raise AccessTokenError(
                    "Could not store the token in the configured keyring. "
                    "Use XBAT_ACCESS_TOKEN or xbat login --ci.",
                    False,
                ) from exc

        self.client.set_access_token(access_token)

        return access_token

    def validate_access_token(self) -> None:
        response = self.client.request(
            "GET",
            "current_user",
        )

        if response.status_code == http.HTTPStatus.UNAUTHORIZED:
            raise AccessTokenError("Access token invalid.")

        response.raise_for_status()
