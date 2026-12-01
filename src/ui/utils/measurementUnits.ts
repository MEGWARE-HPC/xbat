const PREFIXES = "KMGTPEZY";
export const GIGA = 1_000_000_000;

export interface MeasurementUnit {
    label: string;
    base: string;
    factor: number;
}

/** Factor from a displayed unit back to its unprefixed unit. */
export const parseMeasurementUnit = (label: string): MeasurementUnit => {
    const bytes = /^([kKMGTPEZY]?)(i?)(B|Bytes?)(\/s)?$/i.exec(label);
    if (bytes && (!bytes[2] || bytes[1])) {
        const [, prefix, binary, , rate] = bytes;
        const power = prefix ? PREFIXES.indexOf(prefix.toUpperCase()) + 1 : 0;
        return {
            label,
            base: rate ? "B/s" : "B",
            factor: (binary ? 1024 : 1000) ** power
        };
    }

    const count = /^([KMGTPE]?)(FLOPS|UOPS)(\/s)?$/i.exec(label);
    if (count) {
        const [, prefix, base, rate] = count;
        const power = prefix ? PREFIXES.indexOf(prefix.toUpperCase()) + 1 : 0;
        return {
            label,
            base: `${base.toUpperCase()}${rate || ""}`,
            factor: 1000 ** power
        };
    }
    return { label, base: label, factor: 1 };
};

export const commonMeasurementUnit = (
    units: MeasurementUnit[]
): MeasurementUnit =>
    units.reduce((selected, unit) =>
        unit.base === selected.base && unit.factor > selected.factor
            ? unit
            : selected
    );

export const measurementUnitRatio = (
    from: MeasurementUnit,
    to: MeasurementUnit
): number => (from.base === to.base ? from.factor / to.factor : 1);

export const getBaseValues = (trace: {
    unit: string;
    values: number[];
    rawValues?: number[];
}): number[] => {
    if (trace.rawValues) return trace.rawValues;
    const { factor } = parseMeasurementUnit(trace.unit);
    return factor === 1
        ? trace.values
        : trace.values.map((value) => value * factor);
};
