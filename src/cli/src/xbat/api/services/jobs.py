from typing import Any

from ..client import (
    DEFAULT_REQUEST_TIMEOUT,
    DOWNLOAD_REQUEST_TIMEOUT,
    MAX_IDS_PER_REQUEST,
    ApiClient,
    RequestTimeout,
)
from ..models import Job


class JobService:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    def get_jobs(
        self,
        run_ids: list[int] | None = None,
        job_ids: list[int] | None = None,
        *,
        timeout: RequestTimeout = DEFAULT_REQUEST_TIMEOUT,
    ) -> list[Job]:

        if run_ids is not None and job_ids is not None:
            raise ValueError("Specify either run_ids or job_ids, not both.")

        if run_ids is not None and not run_ids:
            return []

        if job_ids is not None and not job_ids:
            return []

        ids = run_ids if run_ids is not None else job_ids

        if ids is not None and len(ids) > MAX_IDS_PER_REQUEST:
            unique_ids = list(dict.fromkeys(ids))

            return [
                job
                for offset in range(
                    0,
                    len(unique_ids),
                    MAX_IDS_PER_REQUEST,
                )
                for job in self.get_jobs(
                    run_ids=(
                        unique_ids[offset : offset + MAX_IDS_PER_REQUEST]
                        if run_ids is not None
                        else None
                    ),
                    job_ids=(
                        unique_ids[offset : offset + MAX_IDS_PER_REQUEST]
                        if job_ids is not None
                        else None
                    ),
                    timeout=timeout,
                )
            ]

        params: dict[str, Any] = {
            "short": "true",
        }

        if run_ids is not None:
            params["runNrs"] = run_ids

        if job_ids is not None:
            params["jobIds"] = job_ids

        response = self.client.request(
            "GET",
            "jobs",
            params=params,
            timeout=timeout,
        )

        response.raise_for_status()

        def optional_dict(value: Any) -> dict[str, Any]:
            return value if isinstance(value, dict) else {}

        def parse_job(job_dict: dict[str, Any]) -> Job:
            configuration = optional_dict(job_dict.get("configuration"))

            jobscript = optional_dict(configuration.get("jobscript"))

            variant = jobscript.get("variantName")

            job_info = optional_dict(job_dict.get("jobInfo"))

            job_state = job_info.get("jobState")

            if isinstance(job_state, list):
                job_state = ",".join(
                    str(state) for state in job_state if state is not None
                )

            state = str(job_state).lower() if job_state else "unknown"

            nodes = optional_dict(job_dict.get("nodes"))

            node_hashes = {
                node["hash"]
                for node in nodes.values()
                if isinstance(node, dict)
                and isinstance(node.get("hash"), str)
                and node["hash"]
            }

            # Hashes represent hardware types, not individual nodes.
            # Validate every node separately.
            node_hashes_complete = bool(nodes) and all(
                isinstance(node, dict)
                and isinstance(node.get("hash"), str)
                and bool(node["hash"])
                for node in nodes.values()
            )

            return Job(
                job_id=int(job_dict["jobId"]),
                state=state,
                run_number=int(job_dict["runNr"]),
                variant=(str(variant) if variant is not None else None),
                node_hashes=node_hashes,
                node_hashes_complete=node_hashes_complete,
            )

        return [parse_job(job) for job in response.json()["data"]]

    def get_job_output(
        self,
        job_id: int,
    ) -> tuple[str | None, str | None]:

        response = self.client.request(
            "GET",
            f"jobs/{job_id}/output",
        )

        response.raise_for_status()

        output = response.json()

        return (
            output["standardOutput"],
            output["standardError"],
        )

    def get_job_metrics(
        self,
        job_id: int,
    ) -> dict[str, list[str]]:

        response = self.client.request(
            "GET",
            "metrics",
            params={"jobId": job_id},
        )

        response.raise_for_status()

        grouped_metrics: dict[str, list[str]] = {}

        for group_name, group in response.json()["metrics"].items():
            grouped_metrics[group_name] = list(group.keys())

        return grouped_metrics

    def get_job_roofline(
        self,
        job_ids: list[int],
    ) -> dict[str, dict[str, Any]]:

        unique_ids = list(dict.fromkeys(job_ids))

        if not unique_ids:
            return {}

        result: dict[str, dict[str, Any]] = {}

        for offset in range(
            0,
            len(unique_ids),
            MAX_IDS_PER_REQUEST,
        ):
            batch = unique_ids[offset : offset + MAX_IDS_PER_REQUEST]

            response = self.client.request(
                "GET",
                "metrics/roofline",
                params={
                    "jobIds": ",".join(map(str, batch)),
                },
                timeout=DOWNLOAD_REQUEST_TIMEOUT,
            )

            response.raise_for_status()

            payload = response.json()

            batch_data = payload["data"]

            missing_ids = {str(job_id) for job_id in payload.get("missing", []) or []}

            result.update(
                {
                    str(job_id): job_data
                    for job_id, job_data in batch_data.items()
                    if str(job_id) not in missing_ids
                }
            )

        return result

    def cancel_job(self, job_id: int) -> None:
        response = self.client.request(
            "POST",
            f"slurm/jobs/{job_id}/cancel",
        )

        response.raise_for_status()
