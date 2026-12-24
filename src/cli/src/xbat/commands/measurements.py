import builtins
import json
import re
import sys
from pathlib import Path
from typing import Annotated

import pandas as pd
import questionary
import typer
from rich import print
from rich.console import Console
from rich.progress import Progress

from ..api import MeasurementGroup, MeasurementLevel
from ..app import app, handle_errors, require_valid_access_token, warn


@app.command(help="Download measurements for a finished job.")
@handle_errors
@require_valid_access_token()
def pull(
    job_id: Annotated[
        int | None,
        typer.Option("--job-id", "-j", help="ID of a finished job.")] = None,
    output_path: Annotated[
        Path | None,
        typer.Option("--output-path", "-o", help="Path to output folder/file."
                     ),
    ] = None,
    group: Annotated[
        MeasurementGroup | None,
        typer.Option("--group", "-g", help="Measurement group."),
    ] = None,
    metric: Annotated[
        str | None,
        typer.Option("--metric", "-m", help="Measurement metric.")] = None,
    level: Annotated[MeasurementLevel,
                     typer.Option("--level", "-l", help="Measurement level."
                                  )] = MeasurementLevel.job,
    node: Annotated[
        str | None,
        typer.Option("--node", "-n", help="Node of measurements.")] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON instead of CSV.")] = False,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            help="Show download progress and print downloaded data.",
        ),
    ] = False,
):
    file_format = "json" if as_json else "csv"
    if group is not None and not metric:
        raise ValueError("--metric is required when --group is specified.")
    if as_json and not metric:
        raise ValueError("JSON requires --metric (and --group if ambiguous).")
    if level not in (MeasurementLevel.job, MeasurementLevel.node) and not node:
        raise ValueError("--node is required below node level.")
    if level == MeasurementLevel.job and node:
        raise ValueError("--node cannot be used at job level.")

    if job_id is None:
        runs = {
            number: run
            for number, run in app.api.benchmark_runs.items()
            if run.state == "done"
        }
        if not runs:
            raise ValueError("No finished benchmark runs found.")
        jobs = {}
        for job in app.api.get_jobs(run_ids=list(runs)):
            run = runs.get(job.run_number)
            if run is None:
                continue
            label = run.name
            if run.config_name:
                label += f" [{run.config_name}]"
            if job.variant:
                label += f" ({job.variant})"
            jobs[job.job_id] = label
        if not jobs:
            raise ValueError("No jobs found in finished benchmark runs.")
        if not sys.stdin.isatty():
            raise ValueError("--job-id is required in non-interactive mode.")
        job_id = questionary.select(
            "Select a job ID:",
            choices=[{
                "name": f"{k} {v}",
                "value": k
            } for k, v in jobs.items()],
        ).ask()
        if job_id is None:
            raise typer.Abort()

    if metric:
        available_metrics = app.api.get_job_metrics(job_id)
        if group is None:
            matches = [
                name for name, metrics in available_metrics.items()
                if metric in metrics
            ]
            if not matches:
                raise ValueError(
                    f'Metric "{metric}" is not available for job {job_id}.')
            if len(matches) > 1:
                raise ValueError(
                    f'Metric "{metric}" is ambiguous ({", ".join(matches)}). '
                    "Specify --group.")
            try:
                group = MeasurementGroup(matches[0])
            except ValueError as exc:
                raise ValueError(
                    f'Unsupported metric group "{matches[0]}".') from exc
        if metric not in available_metrics.get(group.value, []):
            options = ", ".join(available_metrics.get(group.value,
                                                      [])) or "none"
            raise ValueError(f'Metric "{metric}" is not in group "{group}". '
                             f"Available metrics: {options}")

    if output_path is None:
        output_path = Path.cwd()
    if output_path.is_dir():

        def safe_component(value: str) -> str:
            return re.sub(r"[^A-Za-z0-9._-]+", "_",
                          value).strip("._") or "unknown"

        parts = [f"xbat_job-{job_id}", f"group-{group or 'all'}"]
        if metric:
            parts.append(f"metric-{safe_component(metric)}")
        parts.append(f"level-{level}")
        if node:
            parts.append(f"node-{safe_component(node)}")
        output_path = output_path / ("_".join(parts) + f".{file_format}")
        if verbose:
            warn(f"Saving output to {output_path}", category="Info")
    if output_path.suffix.lower() != f".{file_format}":
        warn(f'Output path {output_path} does not end in ".{file_format}"')

    pull_args = (job_id, output_path, group, metric, level, node, file_format)
    if not verbose:
        app.api.download_job_measurements(*pull_args)
        return
    with Progress(console=Console(stderr=True)) as progress:
        task = progress.add_task("Download", total=1)
        app.api.download_job_measurements(
            *pull_args, lambda x: progress.update(task, completed=x))
    if file_format == "csv":
        print(pd.read_csv(output_path))
    else:
        data = json.loads(output_path.read_text(encoding="utf-8"))
        builtins.print(json.dumps(data, indent=2, ensure_ascii=False))
