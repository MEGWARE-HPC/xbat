from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from .auth import AuthService
from .client import (
    DEFAULT_REQUEST_TIMEOUT,
    DOWNLOAD_REQUEST_TIMEOUT,
    ApiClient,
    RequestTimeout,
)
from .errors import AccessTokenError, InsufficientPermissionsError
from .models import (
    BenchmarkRun,
    BenchmarkVariable,
    Configuration,
    Job,
    MeasurementGroup,
    MeasurementLevel,
    Project,
)
from .services import (
    MAX_IDS_PER_REQUEST,
    BenchmarkService,
    ConfigurationService,
    JobService,
    MeasurementService,
    NodeService,
    ProjectService,
)


@dataclass(frozen=True)
class ApiServices:
    auth: AuthService
    benchmarks: BenchmarkService
    jobs: JobService
    nodes: NodeService
    configurations: ConfigurationService
    projects: ProjectService
    measurements: MeasurementService


class Api:

    def __init__(
        self,
        instance_label: str,
        base_url: str,
        version: str,
        access_token: str | None = None,
        *,
        verify_ssl: bool = True,
        session: requests.Session | None = None,
    ) -> None:

        self.client = ApiClient(
            base_url=base_url,
            version=version,
            access_token=access_token,
            verify_ssl=verify_ssl,
            session=session,
        )

        projects = ProjectService(self.client)

        self.services = ApiServices(
            auth=AuthService(
                self.client,
                instance_label,
            ),
            benchmarks=BenchmarkService(self.client),
            jobs=JobService(self.client),
            nodes=NodeService(self.client),
            configurations=ConfigurationService(
                self.client,
                projects,
            ),
            projects=projects,
            measurements=MeasurementService(self.client),
        )

    def close(self) -> None:
        self.client.close()

    # ---------------------------------------------------------
    # Authentication
    # ---------------------------------------------------------

    @property
    def access_token(self) -> str:
        return self.client.access_token

    def authorize(
        self,
        user: str,
        password: str,
        update_keystore: bool,
    ) -> str:
        return self.services.auth.authorize(
            user,
            password,
            update_keystore,
        )

    def validate_access_token(self) -> None:
        self.services.auth.validate_access_token()

    # ---------------------------------------------------------
    # Benchmarks
    # ---------------------------------------------------------

    @property
    def benchmark_runs(self) -> dict[int, BenchmarkRun]:
        return self.services.benchmarks.list_runs()

    def export_runs(
        self,
        run_ids: list[int],
        output_path: Path,
        anonymise: bool = False,
        progress_callback: Callable[[float], None] | None = None,
    ) -> Path:
        return self.services.benchmarks.export_runs(
            run_ids,
            output_path,
            anonymise,
            progress_callback,
        )

    def start_run(
        self,
        config_id: str,
        name: str,
        share_project_ids: Iterable[str] | None = None,
        variables: list[BenchmarkVariable] | None = None,
    ) -> int:
        return self.services.benchmarks.start_run(
            config_id,
            name,
            share_project_ids,
            variables,
        )

    def update_run(
        self,
        run_number: int,
        name: str | None = None,
        share_projects_ids: Iterable[str] | None = None,
    ) -> None:
        self.services.benchmarks.update_run(
            run_number,
            name,
            share_projects_ids,
        )

    def cancel_run(self, run_id: int) -> None:
        self.services.benchmarks.cancel_run(run_id)

    def delete_run(self, run_id: int) -> None:
        self.services.benchmarks.delete_run(run_id)

    # ---------------------------------------------------------
    # Jobs
    # ---------------------------------------------------------

    def get_jobs(
        self,
        run_ids: list[int] | None = None,
        job_ids: list[int] | None = None,
        *,
        timeout: RequestTimeout = DEFAULT_REQUEST_TIMEOUT,
    ) -> list[Job]:
        return self.services.jobs.get_jobs(
            run_ids,
            job_ids,
            timeout=timeout,
        )

    def get_job_output(
        self,
        job_id: int,
    ) -> tuple[str | None, str | None]:
        return self.services.jobs.get_job_output(job_id)

    def get_job_metrics(
        self,
        job_id: int,
    ) -> dict[str, list[str]]:
        return self.services.jobs.get_job_metrics(job_id)

    def get_job_roofline(
        self,
        job_ids: list[int],
    ) -> dict[str, dict[str, Any]]:
        return self.services.jobs.get_job_roofline(job_ids)

    def cancel_job(self, job_id: int) -> None:
        self.services.jobs.cancel_job(job_id)

    # ---------------------------------------------------------
    # Nodes
    # ---------------------------------------------------------

    @property
    def nodes(self) -> dict[str, dict[str, Any]]:
        return self.services.nodes.get_nodes()

    def get_nodes(
        self,
        node_hashes: Iterable[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        return self.services.nodes.get_nodes(node_hashes)

    # ---------------------------------------------------------
    # Configurations
    # ---------------------------------------------------------

    @property
    def configurations(self) -> dict[str, Configuration]:
        return self.services.configurations.list_configurations()

    # ---------------------------------------------------------
    # Projects
    # ---------------------------------------------------------

    @property
    def projects(self) -> list[Project]:
        return self.services.projects.list_projects()

    # ---------------------------------------------------------
    # Measurements
    # ---------------------------------------------------------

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
        return self.services.measurements.download_job_measurements(
            job_id,
            output_path,
            group,
            metric,
            level,
            node,
            file_format,
            progress_callback,
        )


__all__ = [
    "DEFAULT_REQUEST_TIMEOUT",
    "DOWNLOAD_REQUEST_TIMEOUT",
    "MAX_IDS_PER_REQUEST",
    "AccessTokenError",
    "Api",
    "ApiClient",
    "ApiServices",
    "BenchmarkRun",
    "BenchmarkVariable",
    "Configuration",
    "InsufficientPermissionsError",
    "Job",
    "MeasurementGroup",
    "MeasurementLevel",
    "Project",
    "RequestTimeout",
]
