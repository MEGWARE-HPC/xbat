import http
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..client import ApiClient, DOWNLOAD_REQUEST_TIMEOUT
from ..downloads import write_download
from ..models import MeasurementGroup, MeasurementLevel


class MeasurementService:

    def __init__(self, client: ApiClient) -> None:
        self.client = client

    def download_job_measurements(
        self,
        job_id: int,
        output_path: Path,
        group: MeasurementGroup | None,
        metric: str | None,
        level: MeasurementLevel,
        node: str | None,
        file_format: str = "json",
        progress_callback: Callable[[float], None] | None = None,
    ) -> Path:

        if not isinstance(job_id, int):
            raise TypeError("job_id must be an integer.")

        if metric and not group:
            raise ValueError("Cannot select metric if group is not provided.")

        if not metric and group:
            raise ValueError("Metric must be provided if group is given.")

        if level not in (
                MeasurementLevel.job,
                MeasurementLevel.node,
        ) and not node:
            raise ValueError("Select a node when exporting below node level.")

        if level == MeasurementLevel.job and node:
            raise ValueError("A node cannot be selected at job level.")

        if file_format not in ("csv", "json"):
            raise ValueError("Invalid file format.")

        if file_format == "json" and not metric:
            raise ValueError(
                'Single metric must be provided if file format is "json".')

        params: dict[str, Any] = {
            "level": level,
        }

        if group:
            params["group"] = group

        if metric:
            params["metric"] = metric

        if node:
            params["node"] = node

        params = {key: str(value) for key, value in params.items()}

        mime_type = ("application/json"
                     if file_format == "json" else "text/csv")

        with self.client.request(
                "GET",
                f"measurements/{job_id}/{file_format}",
                accept=mime_type,
                params=params,
                stream=True,
                timeout=DOWNLOAD_REQUEST_TIMEOUT,
        ) as response:

            if response.status_code == http.HTTPStatus.BAD_REQUEST:
                raise ValueError("Invalid combination of job, group, metric, "
                                 "level or node.")

            if response.status_code == http.HTTPStatus.NOT_FOUND:
                raise FileNotFoundError(
                    f"No matching measurements found for job {job_id}.")

            response.raise_for_status()

            if response.status_code != http.HTTPStatus.OK:
                raise RuntimeError(
                    f"Unexpected download status {response.status_code}")

            return write_download(
                response,
                output_path,
                progress_callback,
                validate_json=file_format == "json",
            )
