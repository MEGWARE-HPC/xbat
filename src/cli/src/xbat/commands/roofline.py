import builtins
import json
from typing import Annotated

import pandas as pd
import typer

from ..app import app, handle_errors, require_valid_access_token, warn


@app.command(help="Show the roofline model data of one or more finished jobs.")
@handle_errors
@require_valid_access_token()
def roofline(
    job_ids: Annotated[
        list[int],
        typer.Argument(help="ID(s) of finished jobs"),
    ],
    as_json: Annotated[
        bool, typer.Option("--json", help="Output as JSON instead of CSV.")
    ] = False,
):
    jobs_by_id = {job.job_id: job for job in app.api.get_jobs(job_ids=job_ids)}
    missing_jobs = set(job_ids) - jobs_by_id.keys()
    if missing_jobs:
        raise ValueError(f"Jobs not found: {sorted(missing_jobs)}")

    roofline_model_data = app.api.get_job_roofline(job_ids)
    jobs = {}
    node_hashes: set[str] = set()
    for job_id in sorted(set(job_ids)):
        result = roofline_model_data.get(str(job_id))
        if not result:
            warn(f"No Roofline results for job {job_id}.")
            continue
        job = jobs_by_id[job_id]
        if not job.node_hashes_complete:
            warn(
                f"Some node hashes are missing for job {job_id}; "
                "its Roofline ceiling cannot be verified."
            )
        # Collect node hashes only from jobs with valid Roofline data.
        node_hashes.update(job.node_hashes)
        jobs[str(job_id)] = {
            "results": result,
            "node_hashes": sorted(job.node_hashes),
            "node_hashes_complete": job.node_hashes_complete,
        }
    if not jobs:
        raise ValueError("No Roofline results found.")
    node_hash_benchmarks = {
        node_hash: node.get("benchmarks") or {}
        for node_hash, node in app.api.get_nodes(node_hashes).items()
    }
    if as_json:
        builtins.print(
            json.dumps(
                {
                    "node_benchmarks": node_hash_benchmarks,
                    "jobs": jobs,
                },
                indent=2,
                allow_nan=False,
            )
        )
        return

    # One rectangular CSV, not two concatenated tables. Distinguish row types.
    rows = []
    for node_hash, benchmarks in sorted(node_hash_benchmarks.items()):
        rows.append(
            {"record_type": "node", "node_hash": node_hash, "benchmarks": benchmarks}
        )
    for job_key, job_data in jobs.items():
        rows.append(
            {
                "record_type": "job",
                "job_id": job_key,
                "node_hashes": json.dumps(job_data["node_hashes"]),
                "node_hashes_complete": job_data["node_hashes_complete"],
                "results": job_data["results"],
            }
        )
    builtins.print(pd.json_normalize(rows, sep="__").to_csv(index=False), end="")
