import builtins
import math
import os
import shlex
import sys
import time
from enum import Enum
from pathlib import Path
from typing import Annotated

import questionary
import requests
import typer
from rich import print

from ..api import Configuration, Project
from ..app import app, handle_errors, require_valid_access_token, warn


@app.command(help="Show the output and error of a job.")
@handle_errors
@require_valid_access_token()
def log(job: Annotated[int, typer.Argument(help="ID of the finished job.")], ):
    stdout, stderr = app.api.get_job_output(job)
    if not stdout and not stderr:
        raise FileNotFoundError(f"No output or error found for job {job}.")
    if stdout:
        sys.stdout.write(stdout)
        sys.stdout.flush()
    if stderr:
        sys.stderr.write(stderr)
        sys.stderr.flush()


class StartType(str, Enum):
    config = "config"
    job = "job"


def __start_job_script(
    job_script_path: Path | str,
    job_name: str | None,
    share_projects_ids: set[str],
    registration_timeout: float = 120.0,
) -> int:
    if not math.isfinite(registration_timeout) or registration_timeout <= 0:
        raise ValueError("Registration timeout must be positive and finite.")
    if app.connection is None and os.name == "nt":
        raise RuntimeError("Submit Slurm jobs on a POSIX host or via SSH.")
    if not app.check_command_exits("sbatch"):
        raise RuntimeError(
            "No sbatch executable found on the submission host.")
    if not app.check_file_exists(job_script_path):
        raise FileNotFoundError(f"No job script found at: {job_script_path}")

    sbatch_args = [
        "sbatch", "--constraint=xbat", "--exclusive", "--wait-all-nodes=1",
        "--parsable"
    ]
    if job_name:
        sbatch_args.append(f"--job-name={job_name}")
    # Prevent an option-like script filename from being parsed as an option.
    script = str(job_script_path)
    if script.startswith("-"):
        script = "./" + script
    sbatch_args.append(script)

    try:
        status, stdout, stderr = app.exec_cmd(shlex.join(sbatch_args))
    except Exception as exc:
        raise RuntimeError(
            "Could not confirm the Slurm submission result. "
            "Check Slurm before attempting to submit again.") from exc
    if status != 0:
        raise RuntimeError(stderr or stdout
                           or f"sbatch failed (exit {status}).")
    job_id_str = stdout.strip().split(";", 1)[0]
    if not job_id_str.isdecimal():
        raise RuntimeError(
            f"sbatch returned success but an invalid job ID: {stdout!r}. "
            "Check Slurm before submitting again.")
    job_id = int(job_id_str)
    # A successful Slurm submission must remain visible even if XBAT fails.
    warn(f"Slurm job {job_id} submitted; waiting for XBAT registration.",
         category="Info")

    deadline = time.monotonic() + registration_timeout
    last_error: Exception | None = None
    run_number = None
    try:
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                # The jobs endpoint returns 404 until the new job is accessible.
                # Requests timeouts are per socket phase, not strict wall-clock.
                jobs = app.api.get_jobs(
                    job_ids=[job_id],
                    timeout=(min(5.0, remaining / 2), min(10.0,
                                                          remaining / 2)),
                )
                matches = [job for job in jobs if job.job_id == job_id]
                if len(matches) > 1:
                    raise RuntimeError(
                        f"Multiple XBAT jobs found for {job_id}.")
                if matches:
                    run_number = matches[0].run_number
                    break
            except requests.HTTPError as exc:
                if exc.response is None or exc.response.status_code != 404:
                    raise
                last_error = exc
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error = exc
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(1.0, remaining))
    except KeyboardInterrupt:
        warn(f"Stopped waiting; Slurm job {job_id} was not cancelled.")
        raise typer.Abort()
    except Exception as exc:
        raise RuntimeError(
            f"Slurm job {job_id} was submitted, but registration lookup failed. "
            "Do not resubmit automatically.") from exc
    if run_number is None:
        raise TimeoutError(
            f"Slurm job {job_id} was submitted, but XBAT registration could "
            f"not be confirmed within {registration_timeout:g} seconds. "
            "The job may be queued or running; do not resubmit."
        ) from last_error

    if share_projects_ids:
        try:
            app.api.update_run(run_number,
                               share_projects_ids=share_projects_ids)
        except Exception as exc:
            raise RuntimeError(
                f"Slurm job {job_id}, XBAT run #{run_number} was created, "
                "but sharing failed. Update sharing separately.") from exc
    return run_number


def __start_config(
    config_id: str | None,
    job_name: str | None,
    share_projects_ids: set[str],
    share: bool,
) -> int:
    configs: dict[str, Configuration] = app.api.configurations
    if not configs:
        raise ValueError("No accessible configurations found.")
    if config_id is None:
        if not sys.stdin.isatty():
            raise ValueError(
                "A configuration ID is required in non-interactive mode.")
        config_id = questionary.select(
            "Select a configuration:",
            choices=[{
                "name": f"{k} {v}",
                "value": k
            } for k, v in configs.items()],
        ).ask()
        if not config_id:
            raise typer.Abort()
    elif config_id not in configs:
        raise FileNotFoundError(f"No configuration found with ID: {config_id}")
    config = configs[config_id]
    if share:
        visible_ids = {p.project_id for p in config.shared_projects}
        share_projects_ids.update(visible_ids)
        if set(config.shared_project_ids) - visible_ids:
            warn(
                "Some configuration projects are not visible; they are not copied."
            )
        if not visible_ids:
            warn(
                "No shared projects found for this benchmark config:",
                config.name,
            )
    return app.api.start_run(
        config_id,
        job_name if job_name else config.name,
        share_projects_ids,
    )


@app.command(
    help="Start a benchmark run using a config ID or Slurm job script path.")
@handle_errors
@require_valid_access_token()
def start(
    start_type: Annotated[StartType, typer.Argument()] = StartType.config,
    config_id_or_job_script_path: Annotated[
        str | None,
        typer.Argument(help=("The config ID" +
                             " or the path to a Slurm script on the cluster" +
                             " to execute as a benchmark run.")),
    ] = None,
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "-n",
            help="Explicitly name the benchmark run.",
        ),
    ] = None,
    registration_timeout: Annotated[
        float,
        typer.Option(
            "--registration-timeout",
            help="Time budget in seconds for XBAT job registration.",
        ),
    ] = 120.0,
    share_flag: Annotated[
        bool,
        typer.Option(
            "--share",
            "-s",
            help="Share the benchmark run with the benchmark shared projects.",
        ),
    ] = False,
    share_projects: Annotated[
        list[str] | None,
        typer.Option(
            "--share-project",
            "-p",
            help=
            "Explicitly share the benchmark run with these projects by name.",
        ),
    ] = None,
    ci: Annotated[
        bool,
        typer.Option(
            "--ci",
            help="Only print the benchmark run number to stdout on success.",
        ),
    ] = False,
):
    if share_projects is None:
        share_projects = []

    share_projects_ids: set[str] = set()
    if share_projects:
        projects_by_name: dict[str, list[Project]] = {}

        for project in app.api.projects:
            projects_by_name.setdefault(project.name, []).append(project)

        for project_name in share_projects:
            matches = projects_by_name.get(project_name, [])

            if not matches:
                raise ValueError(f"No such project: {project_name}")

            if len(matches) > 1:
                raise ValueError(
                    f"Project name '{project_name}' is ambiguous. "
                    "Please use a unique project name.")

            share_projects_ids.add(matches[0].project_id)

    run_number: int | None = None
    if start_type == StartType.config:
        if ci and config_id_or_job_script_path is None:
            raise ValueError("A configuration ID is required with --ci.")
        run_number = __start_config(config_id_or_job_script_path, name,
                                    share_projects_ids, share_flag)
    elif start_type == StartType.job:
        if config_id_or_job_script_path is None:
            raise ValueError("No path of the job script was provided.")
        if share_flag:
            warn(
                "No shared projects exist for Slurm job script based benchmark runs"
            )
        run_number = __start_job_script(
            config_id_or_job_script_path,
            name,
            share_projects_ids,
            registration_timeout,
        )
    else:
        raise RuntimeError("Unreachable code somehow reached.")

    if ci:
        builtins.print(run_number)
    else:
        print(f"Started benchmark run #{run_number}.")


class StopType(str, Enum):
    runs = "runs"
    jobs = "jobs"


@app.command(help="Stop benchmark runs/jobs.")
@handle_errors
@require_valid_access_token()
def stop(
    stop_type: Annotated[StopType, typer.Argument()],
    nos_or_ids: Annotated[
        list[int],
        typer.Argument(help="The benchmark run numbers/jobs IDs to stop.")],
    quiet: Annotated[
        bool,
        typer.
        Option("--quiet", "-q", help="Do not output and continue on failure."),
    ] = False,
):
    cancel_func = (app.api.cancel_run
                   if stop_type == StopType.runs else app.api.cancel_job)
    failed = False
    for i in nos_or_ids:
        try:
            cancel_func(i)
        except Exception:
            if not quiet:
                raise
            failed = True
    if failed:
        raise typer.Exit(1)
