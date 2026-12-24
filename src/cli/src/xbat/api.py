import http
import json
import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlparse

import keyring
import requests
from keyring.errors import KeyringError

DEFAULT_REQUEST_TIMEOUT = (5, 30)
DOWNLOAD_REQUEST_TIMEOUT = (5, 300)
MAX_IDS_PER_REQUEST = 100


class AccessTokenError(Exception):

    def __init__(self, reason: str, no_credentials: bool = True) -> None:
        super().__init__(reason)
        self.no_credentials = no_credentials


class InsufficientPermissionsError(Exception):

    def __init__(self, reason: str = "Insufficient permissions") -> None:
        super().__init__(reason)


class MeasurementLevel(str, Enum):
    job = "job"
    node = "node"
    socket = "socket"
    numa = "numa"
    device = "device"
    core = "core"
    thread = "thread"

    def __str__(self) -> str:
        return self.value


class MeasurementGroup(str, Enum):
    cpu = "cpu"
    cache = "cache"
    memory = "memory"
    gpu = "gpu"
    energy = "energy"
    disk = "disk"
    interconnect = "interconnect"

    def __str__(self) -> str:
        return self.value


@dataclass
class Project:
    project_id: str
    name: str


@dataclass
class Configuration:
    config_id: str
    name: str
    shared_projects: list[Project]
    shared_project_ids: list[str]

    def __str__(self) -> str:
        if self.shared_projects:
            names = ", ".join(p.name for p in self.shared_projects)
            return f"{self.name} ({names})"

        return self.name


@dataclass
class BenchmarkRun:
    run_number: int
    name: str
    issuer: str
    config_id: str | None
    config_name: str | None
    state: str
    job_ids: list[int]


@dataclass
class Job:
    job_id: int
    state: str
    run_number: int
    variant: str | None
    node_hashes: set[str]
    node_hashes_complete: bool = True


class BenchmarkVariable(TypedDict):
    key: str
    selected: list[str]


def _write_download(
    response: requests.Response,
    output_path: Path,
    progress_callback: Callable[[float], None] | None = None,
    *,
    validate_json: bool = False,
) -> Path:
    """Replace the target only after a successful, complete download."""
    content_length = response.headers.get("content-length")
    total = int(content_length) if content_length is not None else None
    # Requests decodes HTTP content encodings before iter_content yields bytes.
    # A compressed Content-Length therefore cannot validate decoded file size.
    encoded = response.headers.get("content-encoding",
                                   "identity").lower() != "identity"
    downloaded = 0
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb",
                                         dir=output_path.parent,
                                         delete=False) as handle:
            temp_path = Path(handle.name)
            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                if progress_callback and total and not encoded:
                    progress_callback(min(downloaded / total, 1.0))
        if total is not None and not encoded and downloaded != total:
            raise requests.exceptions.ChunkedEncodingError(
                f"Incomplete download: expected {total} bytes, got {downloaded}."
            )
        if validate_json:
            with temp_path.open(encoding="utf-8") as handle:
                json.load(handle)
        if progress_callback:
            progress_callback(1.0)
        temp_path.replace(output_path)
        return output_path
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


class Api:

    def __init__(
        self,
        instance_label: str,
        base_url: str,
        version: str,
        access_token: str | None = None,
        *,
        verify_ssl: bool = True,
    ) -> None:
        self.__instance_label = instance_label
        self.__base_url = base_url.rstrip("/")
        parsed = urlparse(self.__base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("An HTTP(S) base URL is required.")
        self.__token_url = f"{self.__base_url}/oauth/token"
        self.__api_version = version
        self.__api_url = f"{self.__base_url}/api/{self.__api_version}"
        self.__keyring_system = "xbat_cli"
        self.__verify_ssl = verify_ssl
        self.__access_token = access_token

    def __headers_accept(self, mime_type: str) -> dict[str, str]:
        return {"accept": mime_type}

    def authorize(self, user: str, password: str,
                  update_keystore: bool) -> str:
        headers = {
            "Content-Type": "application/x-www-form-urlencoded"
        } | self.__headers_accept("application/json")
        data = {
            "grant_type": "password",
            "username": user,
            "password": password,
            "client_id": user,
        }
        token_response = requests.post(
            self.__token_url,
            headers=headers,
            data=data,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        if token_response.status_code == http.HTTPStatus.UNAUTHORIZED:
            raise AccessTokenError("Invalid credentials provided.", False)
        token_response.raise_for_status()
        access_token = token_response.json()["access_token"]
        if update_keystore:
            try:
                keyring.set_password(self.__keyring_system,
                                     self.__instance_label, access_token)
            except KeyringError as exc:
                raise AccessTokenError(
                    "Could not store the token in the configured keyring. "
                    "Use XBAT_ACCESS_TOKEN or xbat login --ci.",
                    False) from exc
        self.__access_token = access_token
        return access_token

    def __load_access_token(self) -> str:
        access_token = os.getenv("XBAT_ACCESS_TOKEN")
        if not access_token:
            # Fall back on keyring
            try:
                access_token = keyring.get_password(self.__keyring_system,
                                                    self.__instance_label)
            except KeyringError:
                pass
        if not access_token:
            raise AccessTokenError("No access token found.")
        return access_token

    @property
    def access_token(self) -> str:
        # Cache access token to avoid repeated password queries
        if not self.__access_token:
            self.__access_token = self.__load_access_token()
        return self.__access_token

    @property
    def __headers_auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    def validate_access_token(self) -> None:
        response = requests.get(
            f"{self.__api_url}/current_user",
            headers=self.__headers_auth,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        if response.status_code == http.HTTPStatus.UNAUTHORIZED:
            raise AccessTokenError("Access token invalid.")
        response.raise_for_status()

    # region benchmarks
    @property
    def benchmark_runs(self) -> dict[int, BenchmarkRun]:
        benchmark_runs_url = f"{self.__api_url}/benchmarks"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        response = requests.get(
            benchmark_runs_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        runs = response.json()["data"]
        result = {}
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
        export_url = f"{self.__api_url}/benchmarks/export"
        headers = ({
            "Content-Type": "application/json"
        }
                   | self.__headers_accept("application/octet-stream")
                   | self.__headers_auth)
        payload = {
            "runNrs": run_ids,
            "anonymise": anonymise,
        }
        with requests.post(
                export_url,
                headers=headers,
                json=payload,
                stream=True,
                verify=self.__verify_ssl,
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
            return _write_download(response, output_path, progress_callback)

    def start_run(
        self,
        config_id: str,
        name: str,
        share_project_ids: Iterable[str] | None = None,
        variables: list[BenchmarkVariable] | None = None,
    ) -> int:
        if share_project_ids is None:
            share_project_ids = []
        if variables is None:
            variables = []
        url = f"{self.__api_url}/benchmarks"
        headers = self.__headers_auth
        payload = {
            "name": name,
            "configId": config_id,
            "sharedProjects": list(share_project_ids),
            "variables": variables,
        }
        try:
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                verify=self.__verify_ssl,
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
        url = f"{self.__api_url}/benchmarks/{run_number}"
        headers = self.__headers_auth
        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = name
        if share_projects_ids is not None:
            payload["sharedProjects"] = list(share_projects_ids)
        response = requests.patch(
            url,
            headers=headers,
            json=payload,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()

    def cancel_run(self, run_id: int) -> None:
        cancelation_url = f"{self.__api_url}/benchmarks/{run_id}/cancel"
        headers = self.__headers_auth
        response = requests.post(
            cancelation_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()

    def delete_run(self, run_id: int) -> None:
        deletion_url = f"{self.__api_url}/benchmarks/{run_id}"
        headers = self.__headers_auth
        response = requests.delete(
            deletion_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()

    # endregion benchmarks

    # region jobs
    def get_jobs(
        self,
        run_ids: list[int] | None = None,
        job_ids: list[int] | None = None,
        *,
        timeout: tuple[float, float] = DEFAULT_REQUEST_TIMEOUT,
    ) -> list[Job]:
        jobs_url = f"{self.__api_url}/jobs"
        if run_ids is not None and job_ids is not None:
            raise ValueError("Specify either run_ids or job_ids, not both.")

        if run_ids is not None and not run_ids:
            return []

        if job_ids is not None and not job_ids:
            return []
        ids = run_ids if run_ids is not None else job_ids
        if ids is not None and len(ids) > MAX_IDS_PER_REQUEST:
            # Bound URL size when listing large numbers of runs or jobs.
            unique_ids = list(dict.fromkeys(ids))
            return [
                job
                for offset in range(0, len(unique_ids), MAX_IDS_PER_REQUEST)
                for job in self.get_jobs(
                    run_ids=unique_ids[offset:offset + MAX_IDS_PER_REQUEST]
                    if run_ids is not None else None,
                    job_ids=unique_ids[offset:offset + MAX_IDS_PER_REQUEST]
                    if job_ids is not None else None,
                    timeout=timeout,
                )
            ]
        params: dict[str, Any] = {"short": "true"}

        if run_ids is not None:
            params["runNrs"] = run_ids

        if job_ids is not None:
            params["jobIds"] = job_ids

        headers = self.__headers_accept(
            "application/json") | self.__headers_auth

        response = requests.get(
            jobs_url,
            headers=headers,
            params=params,
            verify=self.__verify_ssl,
            timeout=timeout,
        )
        response.raise_for_status()

        def parse_job(job_dict: dict[str, Any]) -> Job:

            def optional_dict(value: Any) -> dict[str, Any]:
                return value if isinstance(value, dict) else {}

            configuration = optional_dict(job_dict.get("configuration"))
            jobscript = optional_dict(configuration.get("jobscript"))
            variant = jobscript.get("variantName")

            job_info = optional_dict(job_dict.get("jobInfo"))
            job_state = job_info.get("jobState")
            if isinstance(job_state, list):
                job_state = ",".join(
                    str(state) for state in job_state if state is not None)
            state = str(job_state).lower() if job_state else "unknown"

            nodes = optional_dict(job_dict.get("nodes"))
            node_hashes = {
                node["hash"]
                for node in nodes.values() if isinstance(node, dict)
                and isinstance(node.get("hash"), str) and node["hash"]
            }
            # A set of hashes counts hardware types, not individual nodes.
            # Check each node separately to detect incomplete benchmark metadata.
            node_hashes_complete = bool(nodes) and all(
                isinstance(node, dict) and isinstance(node.get("hash"), str)
                and bool(node["hash"]) for node in nodes.values())

            return Job(
                job_id=int(job_dict["jobId"]),
                state=state,
                run_number=int(job_dict["runNr"]),
                variant=str(variant) if variant is not None else None,
                node_hashes=node_hashes,
                node_hashes_complete=node_hashes_complete,
            )

        return [parse_job(j) for j in response.json()["data"]]

    def get_job_output(self, job_id: int) -> tuple[str | None, str | None]:
        jobs_url = f"{self.__api_url}/jobs/{job_id}/output"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        response = requests.get(
            jobs_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        output = response.json()
        return output["standardOutput"], output["standardError"]

    def get_job_metrics(self, job_id: int) -> dict[str, list[str]]:
        jobs_url = f"{self.__api_url}/metrics"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        response = requests.get(
            jobs_url,
            headers=headers,
            params={"jobId": job_id},
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        grouped_metrics: dict[str, list[str]] = {}
        for group_name, group in response.json()["metrics"].items():
            grouped_metrics[group_name] = list(group.keys())
        return grouped_metrics

    def get_job_roofline(self, job_ids: list[int]) -> dict[str, dict]:
        unique_ids = list(dict.fromkeys(job_ids))
        if not unique_ids:
            return {}
        url = f"{self.__api_url}/metrics/roofline"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        result: dict[str, dict] = {}
        for offset in range(0, len(unique_ids), MAX_IDS_PER_REQUEST):
            batch = unique_ids[offset:offset + MAX_IDS_PER_REQUEST]

            response = requests.get(
                url,
                headers=headers,
                params={"jobIds": ",".join(map(str, batch))},
                verify=self.__verify_ssl,
                timeout=DOWNLOAD_REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
            batch_data = payload["data"]
            # The backend may return placeholder data for jobs
            # that are explicitly marked as missing.
            missing_ids = {
                str(job_id)
                for job_id in payload.get("missing", []) or []
            }
            result.update({
                str(job_id): job_data
                for job_id, job_data in batch_data.items()
                if str(job_id) not in missing_ids
            })

        return result

    def cancel_job(self, job_id: int) -> None:
        cancelation_url = f"{self.__api_url}/slurm/jobs/{job_id}/cancel"
        headers = self.__headers_auth
        response = requests.post(
            cancelation_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()

    # endregion jobs

    # region nodes
    @property
    def nodes(self) -> dict[str, dict]:
        return self.get_nodes()

    def get_nodes(self,
                  node_hashes: Iterable[str] | None = None) -> dict[str, dict]:
        hashes = sorted(set(node_hashes)) if node_hashes is not None else None
        if hashes == []:
            return {}
        nodes_url = f"{self.__api_url}/nodes"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        response = requests.get(
            nodes_url,
            headers=headers,
            params={"node_hashes": hashes} if hashes is not None else None,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()

    # endregion nodes

    # region configurations
    @property
    def configurations(self) -> dict[str, Configuration]:
        configurations_url = f"{self.__api_url}/configurations"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        response = requests.get(
            configurations_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        configurations = response.json()["data"]
        projects = {p.project_id: p for p in self.projects}

        result = {}

        for c in configurations:
            config_data = c.get("configuration") or {}
            shared_project_ids = list(config_data.get("sharedProjects") or [])

            shared_projects = [
                projects[project_id] for project_id in shared_project_ids
                if project_id in projects
            ]

            config = Configuration(
                config_id=c["_id"],
                name=config_data["configurationName"],
                shared_projects=shared_projects,
                shared_project_ids=shared_project_ids,
            )

            result[config.config_id] = config

        return result

    # endregion configurations

    # region projects
    @property
    def projects(self) -> list[Project]:
        projects_url = f"{self.__api_url}/projects"
        headers = self.__headers_accept(
            "application/json") | self.__headers_auth
        response = requests.get(
            projects_url,
            headers=headers,
            verify=self.__verify_ssl,
            timeout=DEFAULT_REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        return [Project(p["_id"], p["name"]) for p in response.json()["data"]]

    # endregion projects

    # region measurements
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
        if level not in (MeasurementLevel.job,
                         MeasurementLevel.node) and not node:
            raise ValueError("Select a node when exporting below node level.")
        if level == MeasurementLevel.job and node:
            raise ValueError("A node cannot be selected at job level.")
        if file_format not in ["csv", "json"]:
            raise ValueError("Invalid file format.")
        if file_format == "json" and not metric:
            raise ValueError(
                'Single metric must be provided if file format is "json".')
        params: dict[str, Any] = {"level": level}
        if group:
            params["group"] = group
        if metric:
            params["metric"] = metric
        if node:
            params["node"] = node
        for k, v in params.items():
            params[k] = str(v)
        measurement_url = f"{self.__api_url}/measurements/{job_id}/{file_format}"
        mime_type = "application/json" if file_format == "json" else "text/csv"
        headers = self.__headers_accept(mime_type) | self.__headers_auth
        with requests.get(
                measurement_url,
                headers=headers,
                params=params,
                stream=True,
                verify=self.__verify_ssl,
                timeout=DOWNLOAD_REQUEST_TIMEOUT,
        ) as response:
            if response.status_code == http.HTTPStatus.BAD_REQUEST:
                raise ValueError(
                    "Invalid combination of job, group, metric, level or node."
                )
            if response.status_code == http.HTTPStatus.NOT_FOUND:
                raise FileNotFoundError(
                    f"No matching measurements found for job {job_id}.")
            response.raise_for_status()
            if response.status_code != http.HTTPStatus.OK:
                raise RuntimeError(
                    f"Unexpected download status {response.status_code}")
            return _write_download(
                response,
                output_path,
                progress_callback,
                validate_json=file_format == "json",
            )

    # endregion measurements
