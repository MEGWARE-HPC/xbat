import http
from collections.abc import Callable, Iterable
from pathlib import Path

import requests

from ..client import (
    ApiClient,
    DEFAULT_REQUEST_TIMEOUT,
    DOWNLOAD_REQUEST_TIMEOUT,
)
from ..downloads import write_download
from ..errors import InsufficientPermissionsError
from ..models import BenchmarkRun, BenchmarkVariable


class BenchmarkService:

    def __init__(self, client: ApiClient) -> None:
        self.client = client

    def list_runs(self) -> dict[int, BenchmarkRun]:
        response = self.client.request(
            "GET",
            "benchmarks",
        )
        response.raise_for_status()

        runs = response.json()["data"]
        result: dict[int, BenchmarkRun] = {}

        for run in runs:
            config = run.get("configuration") or {}
            config_data = config.get("configuration") or {}

            number = run["runNr"]

            result[number] = BenchmarkRun(
                number,
                run["name"],
                run["issuer"],
                config.get("_id"),
                config_data.get("configurationName"),
                run["state"],
                run.get("jobIds") or [],
            )

        return result

    def export_runs(
        self,
        run_ids: list[int],
        output_path: Path,
        anonymise: bool = False,
        progress_callback: Callable[[float], None] | None = None,
    ) -> Path:

        payload = {
            "runNrs": run_ids,
            "anonymise": anonymise,
        }

        with self.client.request(
                "POST",
                "benchmarks/export",
                accept="application/octet-stream",
                headers={
                    "Content-Type": "application/json",
                },
                json=payload,
                stream=True,
                timeout=DOWNLOAD_REQUEST_TIMEOUT,
        ) as response:

            if response.status_code == http.HTTPStatus.FORBIDDEN:
                raise InsufficientPermissionsError(
                    "Only managers and administrators can export benchmarks.")

            if response.status_code == http.HTTPStatus.NO_CONTENT:
                raise FileNotFoundError(
                    "No benchmark data available for export.")

            response.raise_for_status()

            if response.status_code != http.HTTPStatus.OK:
                raise RuntimeError(
                    f"Unexpected export status {response.status_code}")

            return write_download(
                response,
                output_path,
                progress_callback,
            )

    def start_run(
        self,
        config_id: str,
        name: str,
        share_project_ids: Iterable[str] | None = None,
        variables: list[BenchmarkVariable] | None = None,
    ) -> int:

        payload = {
            "name": name,
            "configId": config_id,
            "sharedProjects": list(share_project_ids or []),
            "variables": variables or [],
        }

        try:
            response = self.client.request(
                "POST",
                "benchmarks",
                json=payload,
                timeout=DEFAULT_REQUEST_TIMEOUT,
            )

        except (requests.ConnectionError, requests.Timeout) as exc:
            raise RuntimeError(
                "Could not confirm the benchmark submission result. "
                "Check the web UI before attempting another submission."
            ) from exc

        response.raise_for_status()

        try:
            run_number = response.json()["data"]["runNr"]

            if type(run_number) is not int:
                raise ValueError("Invalid run number")

            return run_number

        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                "The submission returned success, but no valid run number. "
                "Check the web UI before attempting another submission."
            ) from exc

    def update_run(
        self,
        run_number: int,
        name: str | None = None,
        share_projects_ids: Iterable[str] | None = None,
    ) -> None:

        if name is None and share_projects_ids is None:
            raise ValueError("No values to update run with provided.")

        if name is not None and share_projects_ids is not None:
            raise ValueError("Update the name or shared projects, not both.")

        payload = {}

        if name is not None:
            payload["name"] = name

        if share_projects_ids is not None:
            payload["sharedProjects"] = list(share_projects_ids)

        response = self.client.request(
            "PATCH",
            f"benchmarks/{run_number}",
            json=payload,
        )

        response.raise_for_status()

    def cancel_run(self, run_id: int) -> None:
        response = self.client.request(
            "POST",
            f"benchmarks/{run_id}/cancel",
        )

        response.raise_for_status()

    def delete_run(self, run_id: int) -> None:
        response = self.client.request(
            "DELETE",
            f"benchmarks/{run_id}",
        )

        response.raise_for_status()
