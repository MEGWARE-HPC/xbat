import importlib
import json
import math
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

import matplotlib.ticker as mticker
import numpy as np
from matplotlib import pyplot as plt
from matplotlib.axes import Axes
from rich import print

try:
    importlib.import_module("scienceplots")
except ModuleNotFoundError:
    print("[yellow]Could not import additional styles.[/yellow]",
          file=sys.stderr)


def metric(
    paths: Iterable[Path],
    table: str | None = None,
    output_path: Path | str | None = None,
    show: bool = False,
    ax: Axes | None = None,
    figsize: tuple[float, float] | None = None,
    iteration_in_label: bool = True,
    style: list[str] | None = None,
    dpi: float = 300,
    figure_scale: float = 1,
    job_id_label_mapping: Callable[[str], str] | None = None,
) -> Axes:
    if style is None:
        style = ["default", "grid"]

    if not math.isfinite(figure_scale) or figure_scale <= 0:
        raise ValueError("figure_scale must be a positive finite number.")

    if not math.isfinite(dpi) or dpi <= 0:
        raise ValueError("dpi must be a positive finite number.")

    if ax is not None and figsize is not None:
        raise ValueError(
            'Parameters "ax" and "figsize" are mutually exclusive.')

    if ax is None:
        if figsize is None:
            figsize = (7, 2.5)

        fig = plt.figure(figsize=figsize)
        ax = fig.add_subplot(111)
    else:
        fig = ax.figure

    plotted_traces = 0

    with plt.style.context(style):
        for path in paths:
            data = json.loads(path.read_text(encoding="utf-8"))

            traces = data.get("traces", [])

            if not traces:
                print(f"[yellow]Warning![/yellow] "
                      f"No traces found in {path}")
                continue

            tables = {
                trace.get("table")
                for trace in traces if trace.get("table") is not None
            }

            if table is None and len(tables) > 1:
                raise ValueError(
                    f"File contains multiple traces from different "
                    f"tables. Specify --table: {path}")

            selected_traces = [
                trace for trace in traces
                if table is None or trace.get("table") == table
            ]

            if not selected_traces:
                print(f"[yellow]Warning![/yellow] "
                      f'No trace for table "{table}" in {path}')
                continue

            for trace in selected_traces:
                job_id = str(trace["jobId"])

                variant = trace.get("variant")
                iteration = trace.get("iteration")

                description = trace.get("description", "")

                if isinstance(description, list):
                    description = description[0] if description else ""

                metric_name = str(trace["metric"])
                trace_name = trace.get("name")

                interval = float(trace["interval"])

                if not math.isfinite(interval) or interval < 0:
                    raise ValueError(f"Invalid measurement interval in {path}")

                if "rawUnit" in trace:
                    unit = trace["rawUnit"]

                    if "rawValues" in trace:
                        values = trace["rawValues"]
                    else:
                        scale = float(trace.get("unitScale", 1))

                        if not math.isfinite(scale) or scale <= 0:
                            raise ValueError("Invalid unit scale.")

                        values = [
                            None if value is None else value * scale
                            for value in values
                        ]
                else:
                    unit = trace.get("unit", "")
                    values = trace.get("values", [])

                x = [i * interval for i in range(len(values))]

                if job_id_label_mapping:
                    label = job_id_label_mapping(job_id)
                else:
                    label = str(variant) if variant else f"Job {job_id}"

                if trace_name and (len(selected_traces) > 1
                                   or trace_name != metric_name):
                    label += f": {trace_name}"

                if iteration_in_label and iteration is not None:
                    label += f" #{iteration}"

                ax.plot(x, values, label=label)

                unit = trace.get("unit", "")

                ax.set_ylabel(metric_name + (f" [{unit}]" if unit else ""))

                if description:
                    ax.set_title(str(description))

                plotted_traces += 1

        if plotted_traces == 0:
            raise ValueError("No matching measurement traces were found.")

        ax.set_xlabel("Time [s]")

        handles, _ = ax.get_legend_handles_labels()

        if handles:
            ax.legend()

    fig.set_size_inches(*(dimension * figure_scale
                          for dimension in fig.get_size_inches()))

    fig.tight_layout()

    if output_path:
        fig.savefig(
            output_path,
            dpi=dpi,
            bbox_inches="tight",
        )

    if show:
        plt.show()

    return ax


def roofline_model(
    path: Path,
    precision: str = "dp",
    performance_ceiling: str = "scalar",
    result_type: str = "total",
    output_path: Path | str | None = None,
    show: bool = False,
    ax: Axes | None = None,
    figsize: tuple[float, float] | None = None,
    style: list[str] | None = None,
    dpi: float = 300,
    figure_scale: float = 1,
    plot_cache_bandwidth: bool = False,
    use_linear_scale: bool = False,
    job_id_label_mapping: None | Callable[[str], str] = None,
) -> Axes:
    if style is None:
        style = ["default", "grid"]
    assert not use_linear_scale or plot_cache_bandwidth != use_linear_scale, (
        "Cannot use linear scale when plotting cache bandwidth")
    data = json.loads(path.read_text())
    node_benchmarks = data["node_benchmarks"]
    assert precision in ["sp", "dp"]
    performance_ceiling = performance_ceiling.lower()
    assert performance_ceiling in [
        "scalar", "sse", "avx", "avx512", "avx512_fma"
    ]
    if (
            result_type == "max"
    ):  # TODO Max is a better alias for peak, since it's measured and not theoretical performance
        result_type = "peak"
    if result_type == "mean":
        result_type = "average"
    assert result_type in ["peak", "median", "average", "total"]

    jobs = {}
    for job_id, job_data in data.get("jobs", {}).items():
        try:
            result = job_data["results"][precision][result_type]

            oi = float(result["operational_intensity"])
            performance = float(result["performance"])

        except (KeyError, TypeError, ValueError):
            print(f"[yellow]Warning![/yellow] "
                  f"Invalid Roofline data for job {job_id}")
            continue

        if not (math.isfinite(oi) and math.isfinite(performance) and oi > 0
                and performance > 0):
            print(f"[yellow]Warning![/yellow] "
                  f"Skipping invalid or zero Roofline data for job {job_id}")
            continue

        jobs[job_id] = result

    roofline_model: dict[str, float] = {}
    if len(node_benchmarks) > 1:
        print(
            "[yellow]Multiple node types used! (Using lowest values for roofline ceiling.)[/yellow]"
        )
    for benchmark_data in node_benchmarks.values():
        for k, v in benchmark_data.items():
            if k.startswith("bandwidth") and not (plot_cache_bandwidth
                                                  or k.endswith("mem")):
                continue
            roofline_model[k] = min(roofline_model.get(k, v), v)
    bw_labels = [
        "BW " + k.split("_")[1].replace("mem", "dram").upper()
        for k in roofline_model if k.startswith("bandwidth")
    ]
    bandwidths = [
        v for k, v in roofline_model.items() if k.startswith("bandwidth")
    ]
    performance_metric = "peakflops"
    if precision == "sp":
        performance_metric += "_sp"
    if performance_ceiling != "scalar":
        performance_metric += "_" + performance_ceiling
    peak_flops = roofline_model[performance_metric]
    ridge_points = [peak_flops / bw for bw in bandwidths]

    if not bandwidths:
        raise ValueError(
            "No valid bandwidth ceilings found in node benchmarks.")
    if not ridge_points:
        raise ValueError("Unable to calculate Roofline ridge points.")

    job_oi = [v["operational_intensity"] for v in jobs.values()]
    min_x_peak = min(ridge_points)
    min_x = min(job_oi + ridge_points)
    max_x = max(job_oi + ridge_points)

    if min_x <= 0 or max_x <= 0:
        raise ValueError("Invalid operational intensity range.")

    oi = None
    if use_linear_scale:
        oi = np.linspace(min_x * 0.5, max_x * 1.05, 500)
    else:
        oi = np.logspace(np.log10(min_x / 10), np.log10(max_x * 10), 500)

    def plot_roofline(ax,
                      oi,
                      bw_bytes,
                      peak_flops,
                      label,
                      color=None,
                      linestyle="--"):
        # Ridge point (intersection with peak)
        oi_ridge = peak_flops / bw_bytes

        # Bandwidth segment: left of ridge
        mask_bw = oi <= oi_ridge
        plot = ax.plot if use_linear_scale else ax.loglog
        plot(
            oi[mask_bw],
            bw_bytes * oi[mask_bw],
            label=label,
            color=color,
            linestyle=linestyle,
        )

        return oi_ridge

    with plt.style.context(style):
        if ax is None:
            if figsize is None:
                figsize = (9, 6)
            fig = plt.figure(figsize=figsize)
            ax = fig.add_subplot(111)
        else:
            fig = ax.figure
        ridge_points = []
        for i, (bw, label) in enumerate(zip(bandwidths, bw_labels)):
            ridge = plot_roofline(ax, oi, bw, peak_flops, label, color=f"C{i}")
            ridge_points.append(ridge)
        oi[oi >= min_x_peak]
        label = f"{precision.upper()} Peak FLOPS"
        if performance_ceiling != "scalar":
            label += f" ({performance_ceiling.upper().replace('_', '-')})"
        oi = oi[oi >= min(ridge_points)]
        plot = ax.plot if use_linear_scale else ax.loglog
        plot(
            oi,
            np.full_like(oi, peak_flops),
            color="k",
            linewidth=2,
            label=label,
        )
        markers = ["o", "s", "^", "D", "v", "*"]  # Cycle through
        job_handles = []
        min_performance = np.inf
        for i, (job, v) in enumerate(jobs.items()):
            performance = result[
                "performance_per_node"] * 1e9  # Convert GFLOPs to FLOPs
            min_performance = min(min_performance, performance)
            marker = markers[i % len(markers)]
            handle = ax.scatter(
                v["operational_intensity"],
                performance,
                s=80,
                marker=marker,
                zorder=10,
                label=job_id_label_mapping(job)
                if job_id_label_mapping else job,
            )
            job_handles.append(handle)
        for x in ridge_points:
            valid_performances = [
                v["performance"] * 1e9 for v in jobs.values()
            ]
            y_min = (min(valid_performances) /
                     10 if valid_performances else peak_flops / 100)

            ax.vlines(x,
                      y_min,
                      peak_flops,
                      color="grey",
                      linestyles=":",
                      zorder=5)
        ax.set_ylim(bottom=y_min)
        ax.set_xlabel("Operational Intensity [FLOPs / Byte]")
        ax.set_ylabel("Performance [FLOPS]")
        # TODO Max is a better alias for peak, since it's measured and not theoretical performance
        result_type = "max" if result_type == "peak" else result_type
        ax.set_title(f"Roofline Model ({result_type})")
        scale = "linear" if use_linear_scale else "log"
        ax.set_xscale(scale)
        ax.set_yscale(scale)
        ax.grid(True, which="both", linestyle=":", linewidth=0.5)

        def format_x_ticks(value, tick_number):
            value_fmtd = str(value)
            value_fmtd = value_fmtd.removesuffix(".0")
            return value_fmtd

        def format_y_ticks(value, tick_number):
            if str(value)[0] not in "12346":
                return ""  # Avoid cramped tick labels
            suffixes = [""] + list("kMGTPE")
            for i in range(len(suffixes)):
                if abs(value) < 1000:
                    break
                value /= 1000
            value_fmtd = str(value)
            value_fmtd = value_fmtd.removesuffix(".0")
            return f"{value_fmtd}{suffixes[i]}"

        ax.xaxis.set_major_formatter(mticker.FuncFormatter(format_x_ticks))
        ax.yaxis.set_minor_formatter(mticker.FuncFormatter(format_y_ticks))
        ax.yaxis.set_major_formatter(mticker.FuncFormatter(format_y_ticks))
        handles, labels_ = ax.get_legend_handles_labels()
        bw_peak_handles = handles[:len(bandwidths) + 1]
        bw_peak_labels = labels_[:len(bandwidths) + 1]
        legend1 = ax.legend(
            bw_peak_handles,
            bw_peak_labels,
            loc="upper left",
            fontsize=9,
        )
        legend2 = ax.legend(
            job_handles,
            [str(h.get_label()) for h in job_handles],
            loc="lower right",
            fontsize=9,
            title="Jobs",
        )
        ax.add_artist(legend1)  # Keep the first legend
        for legend in [legend1, legend2]:
            legend.set_frame_on(True)
            frame = legend.get_frame()
            frame.set_facecolor(ax.get_facecolor())  # Match axes background
            frame.set_alpha(1)
        w, h = fig.get_size_inches()
        fig.set_size_inches(w * figure_scale, h * figure_scale)
        fig.tight_layout()
        if output_path:
            plt.savefig(output_path, dpi=dpi, bbox_inches="tight")
        if show:
            plt.show()
        return ax
