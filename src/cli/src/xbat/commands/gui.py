import os
import sys
import webbrowser
from typing import Annotated

import typer
from rich import print

from ..app import app, handle_errors, validate_access_token


@app.command(help="Open the xbat web GUI.")
@handle_errors
def gui(
    run: Annotated[
        int | None,
        typer.Option("--run", "-r", help="Benchmark run to open.")] = None,
    job: Annotated[
        int | None,
        typer.
        Option("--job", "-j", help="Job for which to open the benchmark run."),
    ] = None,
):
    url = app.base_url
    if run and job:
        print(
            "[bold yellow]Warning![/bold yellow]",
            "Job is ignored if benchmark run is given.",
        )
        job = None
    if run:
        validate_access_token()
        if run not in app.api.benchmark_runs:
            raise FileNotFoundError(f"No benchmark run #{run} found.")
    elif job:
        validate_access_token()
        jobs = app.api.get_jobs(job_ids=[job])
        if len(jobs) == 0:
            raise FileNotFoundError(f"No job {job} found.")
        run = jobs[0].run_number
    if run:
        if not url.endswith("/"):
            url += "/"
        url += f"benchmarks/{run}"

    has_display = (not sys.platform.startswith("linux") or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))
    opened = False
    if has_display:
        try:
            opened = webbrowser.open(url)
        except webbrowser.Error:
            pass
    if opened:
        print("Web UI opened at", url)
    else:
        print("Web UI available at", url)
    if app.connection:
        if not sys.stdin.isatty():
            raise ValueError(
                "An interactive terminal is required to keep the SSH tunnel open."
            )
        input("(Press enter to shut down)")
