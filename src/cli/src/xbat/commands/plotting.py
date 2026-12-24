from enum import Enum
from pathlib import Path
from typing import Annotated

import pandas as pd
import typer

from ..app import app, handle_errors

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

    from .. import plot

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

    from .. import plot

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
