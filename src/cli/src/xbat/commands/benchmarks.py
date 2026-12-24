from pathlib import Path
from typing import Annotated

import typer
from rich import print
from rich.progress import Progress
from rich.table import Table

from ..api import BenchmarkRun
from ..app import app, handle_errors, require_valid_access_token, warn


@app.command(help="Output benchmark runs/jobs in a table.")
@handle_errors
@require_valid_access_token()
def ls(
    filter_config: Annotated[
        str | None,
        typer.Option("--config",
                     "-c",
                     help="Filter benchmark runs by configuration name or ID."
                     ),
    ] = None,
    filter_issuer: Annotated[
        str | None,
        typer.Option("--issuer", "-i", help="Filter benchmark runs by issuer."
                     ),
    ] = None,
    list_jobs: Annotated[
        bool,
        typer.Option("--jobs",
                     "-j",
                     help="list individual jobs instead of benchmark runs."),
    ] = False,
    filter_variant: Annotated[
        str | None,
        typer.Option("--variant", "-v", help="Filter jobs by variant name."),
    ] = None,
    no_header: Annotated[
        bool,
        typer.Option("--no-header",
                     "-H",
                     help="Do not print the header for the output table."),
    ] = False,
):
    runs = list(app.api.benchmark_runs.values())
    if filter_issuer:
        runs = [r for r in runs if r.issuer == filter_issuer]

    # Benchmark snapshots remain valid even after configuration removal or rename.
    def get_config(run: BenchmarkRun) -> tuple[str, str]:
        return run.config_id or "N/A", run.config_name or "N/A"

    if filter_config:
        needle = filter_config.casefold()
        runs = [
            run for run in runs if run.config_id == filter_config or (
                run.config_name is not None
                and run.config_name.casefold() == needle)
        ]
    columns = ["run", "name", "config", "config_name", "issuer", "run_state"]
    job_variant_state: dict[int, tuple[str, str]] = {}
    if filter_variant and not list_jobs:
        warn("Option --variant implies --jobs.")
        list_jobs = True
    if list_jobs:
        columns += ["job", "variant", "job_state"]
        for job in app.api.get_jobs(run_ids=[r.run_number for r in runs]):
            variant = job.variant if job.variant else "N/A"
            job_variant_state[job.job_id] = (variant, job.state)
    table = Table(
        show_header=not no_header,
        show_lines=False,
        box=None,
        pad_edge=False,
    )
    for column in columns:
        table.add_column(column)
    for run in runs:
        values: list[str] = [
            str(v) for v in [
                run.run_number,
                run.name,
                *get_config(run),
                run.issuer,
                run.state,
            ]
        ]
        if list_jobs:
            for job_id in run.job_ids:
                variant, job_state = job_variant_state.get(
                    job_id, ("N/A", "unknown"))
                if filter_variant and filter_variant != variant:
                    continue
                table.add_row(*values, str(job_id), variant, job_state)
        else:
            table.add_row(*values)
    print(table)


@app.command(help="Delete benchmark runs.")
@handle_errors
@require_valid_access_token()
def rm(
    runs: Annotated[list[int],
                    typer.Argument(
                        help="The numbers of the benchmark runs to delete.")],
    quiet: Annotated[
        bool,
        typer.
        Option("--quiet", "-q", help="Do not output and continue on failure."),
    ] = False,
):
    failed = False
    for run in runs:
        try:
            app.api.delete_run(run)
        except Exception:
            if not quiet:
                raise
            failed = True
    if failed:
        raise typer.Exit(1)


# TODO Could not yet be tested due to HTTP 403.
@app.command(help="Create a backup of benchmark runs.")
@handle_errors
@require_valid_access_token()
def export(
    runs: Annotated[list[int],
                    typer.Argument(help="IDs of benchmark runs to export.")],
    output_path: Annotated[Path,
                           typer.Argument(
                               help="Output path of the .tgz archive.")],
    anonymise: Annotated[
        bool,
        typer.Option("--anonymise", "-a", help="Anonymise data on export."
                     )] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Do not show progress.")] = False,
):
    if output_path.suffix.lower() != ".tgz":
        print(
            f'[bold yellow]Warning![/bold yellow] Output path "{output_path}" does not end in ".tgz"'
        )
    pull_args = (runs, output_path, anonymise)
    if quiet:
        app.api.export_runs(*pull_args)
    else:
        with Progress() as progress:
            task = progress.add_task("Download", total=1)
            app.api.export_runs(
                *pull_args,
                lambda x: progress.update(task, completed=x),
            )
