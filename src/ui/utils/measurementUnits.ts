import type { Statistics, Trace } from "../types/graph";

export const GIGA = 1e9;

export interface MeasurementUnit {
    label: string;
    rawUnit: string;
    scale: number;
}

export const getMeasurementUnit = (
    trace: Pick<Trace, "unit" | "rawUnit" | "unitScale"> | undefined | null
): MeasurementUnit | null => {
    if (!trace) return null;
    const scale = trace.unitScale;
    if (
        typeof scale !== "number" ||
        !Number.isFinite(scale) ||
        scale <= 0 ||
        typeof trace.rawUnit !== "string" ||
        typeof trace.unit !== "string"
    ) {
        return null;
    }

    return { label: trace.unit, rawUnit: trace.rawUnit, scale };
};

export const commonMeasurementUnit = (
    units: MeasurementUnit[]
): MeasurementUnit | null => {
    const first = units[0];
    if (!first || units.some((unit) => unit.rawUnit !== first.rawUnit))
        return null;

    return units.reduce(
        (selected, unit) => (unit.scale > selected.scale ? unit : selected),
        first
    );
};

export const measurementUnitRatio = (
    source: MeasurementUnit,
    target: MeasurementUnit
): number | null =>
    source.rawUnit === target.rawUnit ? source.scale / target.scale : null;

export const scaleStatistics = (
    statistics: Statistics,
    factor: number
): Statistics => ({
    ...statistics,
    min: statistics.min * factor,
    max: statistics.max * factor,
    avg: statistics.avg * factor,
    median: statistics.median * factor,
    sum: statistics.sum * factor,
    std: statistics.std * factor,
    // Variance scales quadratically.
    var: statistics.var * factor * factor
});

export const getBaseValues = (
    trace: Pick<
        Trace,
        "unit" | "rawUnit" | "unitScale" | "values" | "rawValues"
    >
): number[] | null => {
    if (
        Array.isArray(trace.rawValues) &&
        trace.rawValues.length === trace.values.length
    ) {
        return trace.rawValues;
    }

    const unit = getMeasurementUnit(trace);
    if (!unit) return null;

    return trace.values.map((value) => value * unit.scale);
};
