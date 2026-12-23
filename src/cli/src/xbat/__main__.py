import builtins
import contextlib
import json
import os
import requests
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
import typer
from fabric import Connection  # type: ignore[import-untyped]
from invoke import Context
from rich import print
from rich.console import Console
from rich.progress import Progress
from rich.table import Table

from .api import (
    AccessTokenError,
    Api,
    BenchmarkRun,
    Configuration,
    MeasurementGroup,
    MeasurementLevel,
)

os.environ[
    "MPLBACKEND"] = "WebAgg"  # Seems to be required when plotting from uv.
from . import plot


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
                if self.forward_ctx:
                    self.forward_ctx.close()
                if self.connection:
                    self.connection.close()
        except invoke.exceptions.ThreadException as e:
            if "Address already in use" in str(e):
                print(
                    f"[bold red]Error![/bold red] Local port {app.local_port} is already in use."
                )
                print(
                    "(Close the other application or use a different port: --ssh-forwarding-port <PORT>)"
                )
                raise sys.exit(1)
            raise

    def exec_cmd(self, cmd: str) -> tuple[int, str, str]:
        runner = self.connection if self.connection is not None else Context()
        result = runner.run(cmd, hide=True, warn=True)
        assert result is not None
        return result.exited, result.stdout.strip(), result.stderr.strip()

    def check_command_exits(self, command: str) -> bool:
        return (os.EX_OK == self.exec_cmd(f"command -v {command}")[0] or
                # Try again for Windows CMD
                os.EX_OK == self.exec_cmd(f"where {command}")[0])

    def check_file_exists(self, path: Path | str) -> bool:
        return os.EX_OK == self.exec_cmd(
            f"test -f -- {shlex.quote(str(path))}")[0]


app = App(
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="extended benchmarking automation tool (xbat) CLI.",
)


@app.callback()
def main(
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
    # Just for documentation in help
    access_token: Annotated[
        str | None,
        typer.Option(envvar="XBAT_ACCESS_TOKEN",
                     help="Alternative to using keyring."),
    ] = None,
):
    app.base_url = base_url
    app.instance_label = app.base_url
    show_help = "-h" in sys.argv or "--help" in sys.argv
    parsed_url = urlparse(app.base_url)
    remote_port = parsed_url.port
    if not remote_port:
        remote_port = 443 if parsed_url.scheme.lower() == "https" else 80

    configured_url = urlparse(base_url)

    remote_port = configured_url.port or (443 if configured_url.scheme.lower()
                                          == "https" else 80)

    app.local_port = (ssh_forwarding_port
                      if ssh_forwarding_port is not None else remote_port)

    api_base_url = base_url.rstrip("/")

    if ssh_forwarding_target and not show_help:
        app.connection = Connection(ssh_forwarding_target)

        remote_host = app.connection.run(
            "hostname",
            hide=True,
        ).stdout.strip()

        app.forward_ctx = contextlib.ExitStack()

        forward = app.connection.forward_local(
            app.local_port,
            remote_port=remote_port,
            remote_host=remote_host,
        )

        app.forward_ctx.enter_context(forward)

        # Replace the remote endpoint with the local forwarding endpoint.
        api_base_url = configured_url._replace(
            netloc=f"localhost:{app.local_port}").geturl()

        app.instance_label += (
            f" ({app.local_port}:{ssh_forwarding_target}:{remote_port})")

    app.api = Api(
        app.instance_label,
        api_base_url,
        api_version,
        access_token,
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
        try:
            access_token = app.api.authorize(user, password, not ci)
        except AccessTokenError:
            raise AccessTokenError("Implicit credentials were invalid")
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
        typer.
        Option("--config", "-c", help="Filter benchmark runs by config name."),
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

    configs = app.api.configurations

    def get_config(run: BenchmarkRun) -> tuple[str, str]:
        config = configs.get(run.config_id or "")

        config_name = (run.config_name or (config.name if config else None)
                       or "N/A")

        return run.config_id or "N/A", config_name

    if filter_config:
        needle = filter_config.casefold()

        runs = [
            run for run in runs if (run.config_id == filter_config
                                    or get_config(run)[1].casefold() == needle)
        ]
    columns = ["run", "name", "config", "config_name", "issuer", "run_state"]
    job_variant_state: dict[int, tuple[str, str]] = {}
    if filter_variant and not list_jobs:
        print(
            "[bold yellow]Warning![/bold yellow] Option [italic]--variant[/italic]/[italic]-v[/italic] implies option [italic]--list-jobs[/italic]/[italic]-j[/italic]."
        )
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
                variant, job_state = job_variant_state[job_id]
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
    for run in runs:
        try:
            app.api.delete_run(run)
        except Exception:
            if not quiet:
                raise


@app.command(help="Show the output and error of a job.")
@handle_errors
@require_valid_access_token()
def log(job: Annotated[int, typer.Argument(help="ID of the finished job.")], ):
    stdout, stderr = app.api.get_job_output(job)
    if not stdout and not stderr:
        raise FileNotFoundError(f"No output or error found for job {job}.")
    if stdout:
        Console(highlight=False).print(stdout)
        sys.stdout.flush()
    if stderr:
        Console(highlight=False,
                stderr=True).print(typer.style(stderr, fg=typer.colors.RED))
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

    if output_path is None:
        output_path = Path().absolute()
    file_format = "json" if as_json else "csv"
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
    if output_path.is_dir():
        metric_fmtd = str(metric)
        if metric:
            metric_fmtd = "".join(
                [m[0].upper() + m[1:].lower() for m in metric.split()])
        output_path = output_path / (
            f"xbat_job-{job_id}_group-{group}" +
            (f"_metric-{metric_fmtd}" if metric else "") + f"_level-{level}" +
            (f"_node-{node}" if node else "") + f".{file_format}")
        print(f"[italic white]Saving output to {output_path}[/italic white]")
    if output_path.suffix.lower() != f".{file_format}":
        print(
            f'[bold yellow]Warning![/bold yellow] Output path {output_path} does not end in ".{file_format}"'
        )
    if metric:
        available_metrics = {
            MeasurementGroup(k): v
            for k, v in app.api.get_job_metrics(job_id).items()
        }
        # Try to infer the group
        if not group:
            for k, v in available_metrics.items():
                if metric in v:
                    if group:
                        raise ValueError(
                            f'Metric "{metric}" is ambiguous. (Specify a group!)'
                        )
                    group = MeasurementGroup(k)
        assert group, '"None" should have been handled above'
        if metric not in available_metrics[group]:
            options_list = "\n- ".join([""] + available_metrics[group])
            raise ValueError(
                f'Group "{group}" has not metric "{metric}".\n\nOptions:{options_list}'
            )
    pull_args = (job_id, output_path, group, metric, level, node, file_format)
    if not verbose:
        app.api.download_job_measurements(*pull_args)
    else:
        with Progress() as progress:
            task = progress.add_task("Download", total=1)
            app.api.download_job_measurements(
                *pull_args,
                lambda x: progress.update(task, completed=x),
            )
    if verbose:
        if file_format == "csv":
            df = pd.read_csv(output_path)
            print(df)
        else:
            data = json.loads(output_path.read_text(encoding="utf-8"))

            builtins.print(json.dumps(
                data,
                indent=2,
                ensure_ascii=False,
            ))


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
    job_id_node_hashes = {
        j.job_id: j.node_hashes
        for j in app.api.get_jobs(job_ids=job_ids)
    }
    node_hashes = set().union(*job_id_node_hashes.values())
    node_hash_benchmarks = {
        n["hash"]: n["benchmarks"]
        for n in app.api.nodes.values()
        if "benchmarks" in n and n["hash"] in node_hashes
    }
    roofline_model_data = app.api.get_job_roofline(job_ids)
    if as_json:
        output_json_data = {
            "node_benchmarks": node_hash_benchmarks,
            "jobs": {},
        }
        for job_id, job_data in roofline_model_data.items():
            output_json_data["jobs"][job_id] = {
                "results": job_data,
                "node_hashes": list(job_id_node_hashes[int(job_id)]),
            }
        print(json.dumps(output_json_data, indent=3))
    else:

        def flatten_metrics(data: dict[str, Any],
                            prefix: str | None = None) -> dict:
            metrics: dict[str, float] = {}
            for k, v in data.items():
                full_k = f"{prefix}__{k}" if prefix else k
                if isinstance(v, dict):
                    metrics |= flatten_metrics(v, full_k)
                else:
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        raise TypeError(
                            f"Expected numeric value for {full_k}, got {type(v).__name__}"
                        )

                    metrics[full_k] = v
            return metrics

        def dict_to_csv_data(data_row: dict, data_csv: dict, index_key: str,
                             index_value: Any):
            data_row[index_key] = index_value
            for k in data_csv:
                if k not in data_row:
                    data_row[k] = None  # Ensure row has all columns
            for k, v in data_row.items():
                if k not in data_csv:
                    data_csv[k] = [None] * len(
                        data_csv[index_key])  # Fill new key
                data_csv[k].append(v)

        output_csv_data: dict = {
            "node_hash": [],
        }
        for node_hash, benchmarks in node_hash_benchmarks.items():
            dict_to_csv_data(benchmarks, output_csv_data, "node_hash",
                             node_hash)
        print(pd.DataFrame(output_csv_data).to_csv(index=False))
        output_csv_data = {
            "job_id": [],
            "node_hashes": [],
        }
        for job_id, job_data in roofline_model_data.items():
            row_data = flatten_metrics(job_data)
            row_data["node_hashes"] = (
                "[" + ",".join(f"'{h}'"
                               for h in job_id_node_hashes[int(job_id)]) + "]")
            dict_to_csv_data(row_data, output_csv_data, "job_id", job_id)
        print(pd.DataFrame(output_csv_data).to_csv(index=False))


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
        assert "job" in df.columns and "label" in df.columns, (
            f"Expected columns job and label in {labels_path}.")
        job_labels = dict(zip(df["job"].astype(str), df["label"].astype(str)))

    plot.metric(
        paths=set(input_paths),  # Deduplicate
        table=table,
        output_path=output_path,
        show=output_path is None,
        ax=None,
        figsize=None,
        iteration_in_label=True,
        dpi=300,
        figure_scale=figure_scale,
        job_id_label_mapping=lambda x: job_labels.get(str(x), str(x)),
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
        assert "job" in df.columns and "label" in df.columns, (
            f"Expected columns job and label in {labels_path}.")
        job_labels = dict(zip(df["job"].astype(str), df["label"].astype(str)))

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
        job_id_label_mapping=lambda x: job_labels.get(str(x), str(x)),
        **kwargs,
    )


class StartType(str, Enum):
    config = "config"
    job = "job"


def __start_job_script(
    job_script_path: Path | str,
    job_name: str | None,
    share_projects_ids: set[str],
    ci: bool,
    registration_timeout: float = 120.0,
) -> int:
    if registration_timeout <= 0:
        raise ValueError("Registration timeout must be positive.")

    if not app.check_command_exits("sbatch"):
        raise RuntimeError(
            f"No sbatch executable found. "
            f"(Is Slurm installed on {app.exec_cmd('hostname')[1]}?)")

    if not app.check_file_exists(job_script_path):
        raise FileNotFoundError(
            f"No job script found at this path: {job_script_path}")

    sbatch_args = [
        "sbatch",
        "--constraint=xbat",
        "--exclusive",
        "--wait-all-nodes=1",
        "--parsable",
    ]

    if job_name:
        sbatch_args.append(f"--job-name={job_name}")

    sbatch_args.append(str(job_script_path))

    status, stdout, stderr = app.exec_cmd(shlex.join(sbatch_args))

    if status != os.EX_OK:
        raise RuntimeError((stdout + stderr).strip())

    # Slurm --parsable can return JOBID or JOBID;CLUSTER.
    job_id_str = stdout.strip().split(";", 1)[0]

    if not job_id_str.isdecimal():
        raise RuntimeError(f"Slurm returned an invalid job ID: {stdout!r}")

    job_id = int(job_id_str)

    if not ci:
        print(f"[italic white]Waiting for XBAT to register "
              f"Slurm job {job_id}...[/italic white]")

    deadline = time.monotonic() + registration_timeout
    runs: list[BenchmarkRun] = []
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        try:
            runs = [
                run for run in app.api.benchmark_runs.values()
                if job_id in run.job_ids
            ]
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = exc

        if len(runs) > 1:
            raise RuntimeError(
                f"Multiple XBAT benchmark runs found for Slurm job {job_id}.")

        if runs:
            break

        remaining = deadline - time.monotonic()

        if remaining <= 0:
            break

        try:
            time.sleep(min(1.0, remaining))
        except KeyboardInterrupt:
            raise typer.Abort()

    if not runs:
        raise TimeoutError(
            f"Slurm job {job_id} was submitted successfully, "
            f"but XBAT did not register it within "
            f"{registration_timeout:.0f} seconds. "
            f"The Slurm job may still be running.") from last_error

    run_number = runs[0].run_number

    if share_projects_ids:
        app.api.update_run(
            run_number,
            share_projects_ids=share_projects_ids,
        )

    return run_number


def __start_config(
    config_id: str | None,
    job_name: str | None,
    share_projects_ids: set[str],
    share: bool,
) -> int:
    configs: dict[str, Configuration] = app.api.configurations
    if config_id is None:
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
        share_projects_ids.update(p.project_id for p in config.shared_projects)
        if len(share_projects_ids) == 0:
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
            help="Maximum time in seconds to wait for XBAT job registration.",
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
        projects_by_name: dict[str, list[Any]] = {}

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
            ci,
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
    for i in nos_or_ids:
        try:
            cancel_func(i)
        except Exception:
            if not quiet:
                raise


# TODO Could not yet be tested due to HTTP 403.
@app.command(help="Create a backup of benchmark runs.")
@handle_errors
@require_valid_access_token()
def export(
    runs: Annotated[list[int],
                    typer.Argument(help="IDs of benchmark runs to export.")],
    output_path: Annotated[Path, typer.Argument(help="CSV output path.")],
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
    url = f"http://localhost:{app.local_port}" if app.connection else app.base_url
    if run and job:
        print(
            "[bold yellow]Warning![/bold yellow]",
            "Job is ignored if benchmark run is given.",
        )
        job = None
    if run:
        validate_access_token()
        if run not in app.api.benchmark_runs:
            raise FileNotFoundError("No benchmark run #{run} found.")
    elif job:
        validate_access_token()
        jobs = app.api.get_jobs(job_ids=[job])
        if len(jobs) == 0:
            raise FileNotFoundError("No job {job} found.")
        run = jobs[0].run_number
    if run:
        if not url.endswith("/"):
            url += "/"
        url += f"benchmarks/{run}"

    def can_open_url() -> bool:
        if sys.platform.startswith("linux"):
            display = os.environ.get("DISPLAY")
            wayland = os.environ.get("WAYLAND_DISPLAY")
            if not (display or wayland):
                # No GUI environment detected
                return False
        for browser_name in [
                None,
                "firefox",
                "mozilla",
                "netscape",
                "safari",
                "chrome",
                "chromium",
                "opera",
                "edge",
        ]:
            try:
                browser = (webbrowser.get(browser_name)
                           if browser_name else webbrowser.get())
                if not isinstance(browser, webbrowser.BackgroundBrowser):
                    return True
            except webbrowser.Error:
                pass
        return False

    if can_open_url():
        webbrowser.open(url)
        try:
            time.sleep(3)
        except KeyboardInterrupt:
            raise typer.Abort()
        print("Web UI opened at", url)
    else:
        print("Web UI running at", url)
    if app.connection:
        input("(Press enter to shut down)")


if __name__ == "__main__":
    app()
