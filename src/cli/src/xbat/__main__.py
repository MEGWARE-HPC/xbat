import builtins
import contextlib
import json
import math
import os
import re
import shlex
import sys
import time
import webbrowser
from collections.abc import Callable
from enum import Enum
from functools import wraps
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

import click  # type: ignore[import-not-found]
import invoke.exceptions
import pandas as pd
import questionary
import requests
import typer
from fabric import Connection  # type: ignore[import-untyped]
from invoke import Context
from rich import print
from rich.console import Console
from rich.progress import Progress
from rich.table import Table

from .api import (AccessTokenError, Api, BenchmarkRun, Configuration,
                  MeasurementGroup, MeasurementLevel, Project)


def warn(*args: Any, category: str = "Warning", **kwargs: Any) -> None:
    print(f"[bold yellow]{category}:[/bold yellow]",
          *args,
          **kwargs,
          file=sys.stderr)


class App(typer.Typer):
    base_url: str
    instance_label: str
    local_port: int
    api: Api
    connection: Connection | None = None
    forward_ctx: contextlib.ExitStack | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        try:
            try:
                return super().__call__(*args, **kwargs)
            finally:
                try:
                    if self.forward_ctx:
                        self.forward_ctx.close()
                finally:
                    self.forward_ctx = None
                    if self.connection:
                        try:
                            self.connection.close()
                        finally:
                            self.connection = None
        except invoke.exceptions.ThreadException as e:
            if "Address already in use" in str(e):
                print(
                    f"[bold red]Error![/bold red] Local port {app.local_port} is already in use."
                )
                print(
                    "(Close the other application or use a different port: --ssh-forwarding-port <PORT>)"
                )
                raise SystemExit(1)
            raise

    def exec_cmd(self, cmd: str) -> tuple[int, str, str]:
        runner = self.connection if self.connection is not None else Context()
        result = runner.run(cmd, hide=True, warn=True)
        assert result is not None
        return result.exited, result.stdout.strip(), result.stderr.strip()

    def check_command_exits(self, command: str) -> bool:
        return self.exec_cmd(f"command -v {shlex.quote(command)}")[0] == 0

    def check_file_exists(self, path: Path | str) -> bool:
        if self.connection is None:
            return Path(path).is_file()
        return self.exec_cmd(f"test -f {shlex.quote(str(path))}")[0] == 0


app = App(
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="extended benchmarking automation tool (xbat) CLI.",
)


@app.callback()
def main(
    ctx: typer.Context,
    ssh_forwarding_target: Annotated[
        str | None,
        typer.Option(
            envvar="XBAT_SSH_FORWARDING_TARGET",
            help="SSH target for proxying xbat CLI through.",
        ),
    ] = None,
    ssh_forwarding_port: Annotated[
        int | None,
        typer.Option(
            envvar="XBAT_SSH_FORWARDING_PORT",
            help="Local port being forwarded. (Otherwise, use remote port.)",
        ),
    ] = None,
    base_url: Annotated[str, typer.Option(
        envvar="XBAT_BASE_URL")] = "https://demo.xbat.dev",
    api_version: Annotated[str,
                           typer.Option(envvar="XBAT_API_VERSION")] = "v1",
    access_token: Annotated[
        str | None,
        typer.Option(
            envvar="XBAT_ACCESS_TOKEN",
            help=
            "Alternative to keyring (prefer XBAT_ACCESS_TOKEN over command-line tokens)."
        ),
    ] = None,
    insecure: Annotated[
        bool,
        typer.Option("--insecure",
                     envvar="XBAT_INSECURE",
                     help="Disable HTTPS certificate verification (unsafe)."),
    ] = False,
):
    # Plotting only reads local files; never open SSH/API connections here.
    if ctx.invoked_subcommand == "plot":
        return

    base_url = base_url.rstrip("/")
    try:
        configured_url = urlparse(base_url)
        remote_port = configured_url.port
        if remote_port is None:
            remote_port = 443 if configured_url.scheme == "https" else 80
        if not 1 <= remote_port <= 65535:
            raise ValueError("Remote port must be between 1 and 65535.")
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--base-url") from exc
    if (configured_url.scheme not in ("http", "https")
            or configured_url.hostname is None
            or configured_url.username is not None
            or configured_url.password is not None or configured_url.query
            or configured_url.fragment):
        raise typer.BadParameter(
            "Expected an HTTP(S) URL without credentials, query or fragment.",
            param_hint="--base-url",
        )
    app.base_url = base_url
    app.instance_label = base_url
    app.local_port = (ssh_forwarding_port
                      if ssh_forwarding_port is not None else remote_port)
    if not 1 <= app.local_port <= 65535:
        raise typer.BadParameter("Port must be between 1 and 65535.",
                                 param_hint="--ssh-forwarding-port")

    show_help = "-h" in sys.argv or "--help" in sys.argv
    if ssh_forwarding_target and not show_help:
        app.connection = Connection(ssh_forwarding_target)
        app.forward_ctx = contextlib.ExitStack()
        forward = app.connection.forward_local(
            app.local_port,
            remote_port=remote_port,
            remote_host=configured_url.hostname,
            local_host="127.0.0.1",
        )
        app.forward_ctx.enter_context(forward)
        app.base_url = configured_url._replace(
            netloc=f"127.0.0.1:{app.local_port}").geturl()
        app.instance_label += (
            f" ({app.local_port}:{ssh_forwarding_target}:{remote_port})")

    app.api = Api(
        app.instance_label,
        app.base_url,
        api_version,
        access_token,
        verify_ssl=not insecure,
    )


def handle_errors(func: Callable) -> Callable:

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except Exception as e:
            if isinstance(e, typer.Exit):
                sys.exit(e.exit_code)
            if isinstance(e, click.exceptions.Abort):
                raise
            print("[bold red]Error![/bold red]", e, file=sys.stderr)
            if isinstance(e, AccessTokenError) and e.no_credentials:
                app_name = os.path.basename(sys.argv[0])
                print(
                    f"Authenticate by running [green]{app_name} login[/green]!",
                    file=sys.stderr,
                )
            raise typer.Exit(code=1)

    return wrapper


@app.command(help="Update the xbat API access token.")
@handle_errors
def login(ci: Annotated[
    bool,
    typer.Option("--ci",
                 help="Use non-interactive mode (CI) and output token only."),
] = False, ):
    access_token: str | None = None
    user = os.getenv("XBAT_USER")
    password = os.getenv("XBAT_PASS")
    if not ci:
        print(
            f"[italic white]setting credentials for {app.instance_label}[/italic white]"
        )
    if ci and (not user or not password):
        raise ValueError(
            "When using the option --ci, credentials must be provided "
            "using the environment variables XBAT_USER and XBAT_PASS.")
    if not ci and user and password:
        print("[bold blue]Found credentials in environment![/bold blue]")
        access_token = app.api.authorize(user, password, not ci)
    if not access_token:
        user = user if ci else typer.prompt("User", default=user)
        password = password if ci else typer.prompt("Password",
                                                    hide_input=True)
        assert user, "User was None"
        assert password, "Password was None"
        access_token = app.api.authorize(user, password, not ci)
    if ci:
        builtins.print(access_token)
    else:
        print("Access token was updated.")


@handle_errors
def validate_access_token() -> None:
    app.api.validate_access_token()


def require_valid_access_token() -> Callable:

    def decorator(func: Callable) -> Callable:

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            validate_access_token()
            return func(*args, **kwargs)

        return wrapper

    return decorator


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


@app.command(help="Show the roofline model data of one or more finished jobs.")
@handle_errors
@require_valid_access_token()
def roofline(
    job_ids: Annotated[
        list[int],
        typer.Argument(help="ID(s) of finished jobs"),
    ],
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Output as JSON instead of CSV.")] = False,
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
            warn(f"Some node hashes are missing for job {job_id}; "
                 "its Roofline ceiling cannot be verified.")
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
                allow_nan=False))
        return

    # One rectangular CSV, not two concatenated tables. Distinguish row types.
    rows = []
    for node_hash, benchmarks in sorted(node_hash_benchmarks.items()):
        rows.append({
            "record_type": "node",
            "node_hash": node_hash,
            "benchmarks": benchmarks
        })
    for job_key, job_data in jobs.items():
        rows.append({
            "record_type": "job",
            "job_id": job_key,
            "node_hashes": json.dumps(job_data["node_hashes"]),
            "node_hashes_complete": job_data["node_hashes_complete"],
            "results": job_data["results"]
        })
    builtins.print(pd.json_normalize(rows, sep="__").to_csv(index=False),
                   end="")


plotting_app = typer.Typer(help="Plotting commands.")
app.add_typer(plotting_app, name="plot")


@plotting_app.command(help="Plot downloaded trace(s).", name="metric")
@handle_errors
def plot_metric(
    input_paths: Annotated[
        list[Path],
        typer.Argument(
            help=
            "Downloaded JSON input file(s) containing traces for the same metric.",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
        ),
    ],
    table: Annotated[
        str | None,
        typer.Option(
            "--table",
            "-t",
            help=
            "The database table of the trace to plot. (Required if file contains multiple traces.)",
        ),
    ] = None,
    output_path: Annotated[
        Path | None,
        typer.Option("--output-path", "-o", help="Output path of the figure."),
    ] = None,
    style: Annotated[
        list[str] | None,
        typer.Option("--style", "-s", help="Matplotlib style(s) to use."),
    ] = None,
    figure_scale: Annotated[
        float,
        typer.
        Option("--figure-scale", "-f", help="Uniform figure scaling factor."),
    ] = 1,
    labels_path: Annotated[
        Path | None,
        typer.Option(
            "--labels",
            "-L",
            help="CSV file mapping job to label.",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
        ),
    ] = None,
):
    kwargs: dict[str, list[str]] = {}
    if style is not None:
        kwargs["style"] = style

    job_labels = {}
    if labels_path is not None:
        df = pd.read_csv(labels_path)
        if not {"job", "label"}.issubset(df.columns):
            raise ValueError(
                f"Expected columns job and label in {labels_path}.")
        job_labels = dict(zip(df["job"].astype(str), df["label"].astype(str)))

    from . import plot

    plot.metric(
        paths=list(dict.fromkeys(input_paths)),
        table=table,
        output_path=output_path,
        show=output_path is None,
        ax=None,
        figsize=None,
        iteration_in_label=True,
        dpi=300,
        figure_scale=figure_scale,
        job_id_label_mapping=(lambda x: job_labels.get(str(x), str(x)))
        if labels_path is not None else None,
        **kwargs,
    )


class PrecisionType(str, Enum):
    SP = "sp"
    DP = "dp"


class PerformanceCeilingType(str, Enum):
    SCALAR = "scalar"
    SSE = "sse"
    AVX = "avx"
    AVX512 = "avx512"
    AVX512_FMA = "avx512_fma"


class ResultType(str, Enum):
    Max = "max"
    Median = "median"
    Average = "average"
    Total = "total"


@plotting_app.command(help="Plot roofline model.", name="roofline")
@handle_errors
def plot_roofline_model(
    input_path: Annotated[
        Path,
        typer.Argument(
            help="Downloaded JSON input file containing roofline model data.",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
        ),
    ],
    precision: Annotated[
        PrecisionType,
        typer.Option("--precision", "-p", help="Floating point precision."),
    ] = PrecisionType.DP,
    performance_ceiling: Annotated[
        PerformanceCeilingType,
        typer.Option("--ceiling", "-c", help="Performance ceiling type."),
    ] = PerformanceCeilingType.SCALAR,
    result_type: Annotated[
        ResultType,
        typer.Option("--type", "-t", help="Perfromance result type."),
    ] = ResultType.Total,
    output_path: Annotated[
        Path | None,
        typer.Option("--output-path", "-o", help="Output path of the figure."),
    ] = None,
    style: Annotated[
        list[str] | None,
        typer.Option("--style", "-s", help="Matplotlib style(s) to use."),
    ] = None,
    figure_scale: Annotated[
        float,
        typer.
        Option("--figure-scale", "-f", help="Uniform figure scaling factor."),
    ] = 1,
    plot_cache_bandwidth: Annotated[
        bool,
        typer.Option(
            "--bandwidth-all",
            "-b",
            help="Plot cache bandwidth lines in addition to DRAM.",
        ),
    ] = False,
    use_linear_scale: Annotated[
        bool,
        typer.Option(
            "--linear-scale",
            "-l",
            help="Plot using linear instead of logarithmic scale.",
        ),
    ] = False,
    labels_path: Annotated[
        Path | None,
        typer.Option(
            "--labels",
            "-L",
            help="CSV file mapping job to label.",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
        ),
    ] = None,
):
    kwargs: dict[str, list[str]] = {}
    if style is not None:
        kwargs["style"] = style

    job_labels = {}
    if labels_path is not None:
        df = pd.read_csv(labels_path)
        if not {"job", "label"}.issubset(df.columns):
            raise ValueError(
                f"Expected columns job and label in {labels_path}.")
        job_labels = dict(zip(df["job"].astype(str), df["label"].astype(str)))

    from . import plot

    plot.roofline_model(
        path=input_path,
        precision=precision.value.lower(),
        performance_ceiling=performance_ceiling.value,
        result_type=result_type.value,
        output_path=output_path,
        show=output_path is None,
        ax=None,
        figsize=None,
        dpi=300,
        figure_scale=figure_scale,
        plot_cache_bandwidth=plot_cache_bandwidth,
        use_linear_scale=use_linear_scale,
        job_id_label_mapping=(lambda x: job_labels.get(str(x), str(x)))
        if labels_path is not None else None,
        **kwargs,
    )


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


if __name__ == "__main__":
    app()
