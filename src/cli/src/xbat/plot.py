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
from matplotlib.figure import Figure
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
        style = ["default", "grid"
                 ] if "grid" in plt.style.available else ["default"]
    _validate_plot_options(ax, figsize, figure_scale, dpi)

    series = []
    measurement_key = None
    description = ""
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        traces = data.get("traces") or []
        tables = {trace.get("table") for trace in traces}
        if table is None and len(tables) > 1:
            raise ValueError(f"Multiple tables in {path}; specify --table.")
        selected = [
            trace for trace in traces
            if table is None or trace.get("table") == table
        ]
        if not selected:
            print(f"[yellow]No matching traces in {path}[/yellow]",
                  file=sys.stderr)
            continue
        for trace in selected:
            # Backend chooses a display prefix independently for each export.
            # Compare canonical values, never differently scaled display values.
            if "rawUnit" in trace:
                unit = trace["rawUnit"]
                if "rawValues" in trace:
                    values = trace["rawValues"]
                else:
                    values = trace.get("values") or []
                    if "unitScale" not in trace and trace.get("unit",
                                                              unit) != unit:
                        raise ValueError(f"Missing unit scale in {path}.")
                    scale = float(trace.get("unitScale", 1))
                    if not math.isfinite(scale) or scale <= 0:
                        raise ValueError(f"Invalid unit scale in {path}.")
                    values = [None if v is None else v * scale for v in values]
            else:
                # Legacy exports: only compare traces with the same unit label.
                unit = trace.get("unit", "")
                values = trace.get("values") or []
            if not values:
                continue
            interval = float(trace["interval"])
            if not math.isfinite(interval) or interval <= 0:
                raise ValueError(f"Invalid measurement interval in {path}.")
            key = (
                trace.get("group"),
                trace["metric"],
                trace.get("table"),
                trace.get("level"),
                bool(trace.get("deciles")),
                unit,
                "rawUnit" in trace,
            )
            if measurement_key is None:
                measurement_key = key
            elif measurement_key != key:
                raise ValueError(
                    "Cannot compare traces with different metrics, tables, "
                    "levels, decile modes, unit formats or units.")
            job_id = str(trace["jobId"])
            variant = trace.get("variant")
            label = (job_id_label_mapping(job_id) if job_id_label_mapping else
                     f"Job {job_id}" + (f" ({variant})" if variant else ""))
            trace_name = trace.get("name")
            if trace_name and (len(selected) > 1
                               or trace_name != trace["metric"]):
                label += f": {trace_name}"
            if trace.get("node"):
                label += f" @ {trace['node']}"
            if iteration_in_label and trace.get("iteration") is not None:
                label += f" #{trace['iteration']}"
            series.append(
                ([i * interval for i in range(len(values))], values, label))
            if not description:
                description = trace.get("description") or ""
                if isinstance(description, list):
                    description = description[0] if description else ""

    if not series or measurement_key is None:
        raise ValueError("No matching measurement traces were found.")
    with plt.style.context(style):
        if ax is None:
            fig, ax = plt.subplots(figsize=figsize or (7, 2.5))
        else:
            root = ax.get_figure(root=True)
            if not isinstance(root, Figure):
                raise ValueError(
                    "The axes must belong to a matplotlib Figure.")
            fig = root
        for x, values, label in series:
            ax.plot(x, values, label=label)
        metric_name, unit = measurement_key[1], measurement_key[-2]
        ax.set_ylabel(metric_name + (f" [{unit}]" if unit else ""))
        if description:
            ax.set_title(str(description))
        ax.set_xlabel("Relative time [s]")
        ax.legend()
        fig.set_size_inches(*(dimension * figure_scale
                              for dimension in fig.get_size_inches()))
        fig.tight_layout()
        if output_path:
            fig.savefig(output_path, dpi=dpi, bbox_inches="tight")
        if show:
            plt.show()
        return ax


def _validate_plot_options(
    ax: Axes | None,
    figsize: tuple[float, float] | None,
    figure_scale: float,
    dpi: float,
) -> None:
    if not math.isfinite(figure_scale) or figure_scale <= 0:
        raise ValueError("figure_scale must be positive and finite.")
    if not math.isfinite(dpi) or dpi <= 0:
        raise ValueError("dpi must be positive and finite.")
    if ax is not None and figsize is not None:
        raise ValueError(
            'Parameters "ax" and "figsize" are mutually exclusive.')


def _positive_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number > 0 else None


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
        style = ["default", "grid"
                 ] if "grid" in plt.style.available else ["default"]
    _validate_plot_options(ax, figsize, figure_scale, dpi)
    if use_linear_scale and plot_cache_bandwidth:
        raise ValueError(
            "Cannot use linear scale when plotting cache bandwidth.")
    if precision not in ("sp", "dp"):
        raise ValueError("Precision must be sp or dp.")
    performance_ceiling = performance_ceiling.lower()
    if performance_ceiling not in ("scalar", "sse", "avx", "avx512",
                                   "avx512_fma"):
        raise ValueError("Unsupported performance ceiling.")
    result_type = {
        "max": "peak",
        "mean": "average"
    }.get(result_type, result_type)
    if result_type not in ("peak", "median", "average", "total"):
        raise ValueError("Unsupported result type.")

    data = json.loads(path.read_text(encoding="utf-8"))
    node_benchmarks = data["node_benchmarks"]
    jobs = {}
    required_hashes = set()
    for job_id, job_data in data.get("jobs", {}).items():
        try:
            result = job_data["results"][precision][result_type]
            intensity = _positive_number(result["operational_intensity"])
            per_node = _positive_number(result.get("performance_per_node"))
        except (KeyError, TypeError):
            intensity = per_node = None
        # Older files may not include per-node performance. Do not silently
        # guess the node count from the distinct *hardware hashes*.
        if intensity is None or per_node is None:
            print(
                f"[yellow]Skipping job {job_id}: missing or invalid "
                f"per-node Roofline data.[/yellow]",
                file=sys.stderr)
            continue
        hashes = set(job_data.get("node_hashes") or [])
        if job_data.get("node_hashes_complete") is False:
            raise ValueError(f"Some node hashes are missing for job {job_id}.")
        if not hashes or not hashes.issubset(node_benchmarks):
            raise ValueError(
                f"Missing benchmark data for node types of job {job_id}.")
        performance = per_node * 1e9  # GFLOP/s -> FLOP/s per node
        if not math.isfinite(performance):
            print(
                f"[yellow]Skipping job {job_id}: performance overflow.[/yellow]",
                file=sys.stderr)
            continue
        required_hashes.update(hashes)
        jobs[job_id] = (intensity, performance)
    if not jobs:
        raise ValueError(
            "No valid per-node Roofline points found. Re-download the data.")

    performance_metric = "peakflops" + ("_sp" if precision == "sp" else "")
    if performance_ceiling != "scalar":
        performance_metric += "_" + performance_ceiling
    benchmark_data = [node_benchmarks[h] for h in sorted(required_hashes)]

    def common_ceiling(key: str) -> float | None:
        values = [
            _positive_number(benchmarks.get(key))
            for benchmarks in benchmark_data
        ]
        if any(value is None for value in values):
            return None
        return min(value for value in values if value is not None)

    peak_flops = common_ceiling(performance_metric)
    dram = common_ceiling("bandwidth_mem")
    if peak_flops is None or dram is None:
        raise ValueError(
            f"Missing or invalid {performance_metric}/DRAM ceilings "
            "for at least one node type.")
    bandwidths = [dram]
    bw_labels = ["BW DRAM"]
    if plot_cache_bandwidth:
        for key in ("l1", "l2", "l3"):
            value = common_ceiling(f"bandwidth_{key}")
            if value is not None:
                bandwidths.append(value)
                bw_labels.append(f"BW {key.upper()}")
            else:
                print(
                    f"[yellow]Omitting {key.upper()}: unavailable on some node types."
                    "[/yellow]",
                    file=sys.stderr)
    if len(required_hashes) > 1:
        print(
            "[yellow]Multiple node types: using lowest common ceilings "
            "(conservative reference, not a per-node hardware model).[/yellow]",
            file=sys.stderr)

    ridge_points = [peak_flops / bw for bw in bandwidths]
    job_oi = [point[0] for point in jobs.values()]
    min_x = min(job_oi + ridge_points)
    max_x = max(job_oi + ridge_points)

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
            root = ax.get_figure(root=True)
            if not isinstance(root, Figure):
                raise ValueError(
                    "The axes must belong to a matplotlib Figure.")
            fig = root
        ridge_points = []
        for i, (bw, label) in enumerate(zip(bandwidths, bw_labels)):
            ridge = plot_roofline(ax, oi, bw, peak_flops, label, color=f"C{i}")
            ridge_points.append(ridge)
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
        for i, (job, (intensity, performance)) in enumerate(jobs.items()):
            marker = markers[i % len(markers)]
            handle = ax.scatter(
                intensity,
                performance,
                s=80,
                marker=marker,
                zorder=10,
                label=job_id_label_mapping(job)
                if job_id_label_mapping else job,
            )
            job_handles.append(handle)
        y_min = 0 if use_linear_scale else min(
            peak_flops, *(point[1] for point in jobs.values())) / 10
        for x in ridge_points:
            ax.vlines(x,
                      y_min,
                      peak_flops,
                      color="grey",
                      linestyles=":",
                      zorder=5)
        ax.set_ylim(bottom=y_min)
        ax.set_xlabel("Operational Intensity [FLOPs / Byte]")
        ax.set_ylabel("Performance per node [FLOP/s]")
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
            fig.savefig(output_path, dpi=dpi, bbox_inches="tight")
        if show:
            plt.show()
        return ax
