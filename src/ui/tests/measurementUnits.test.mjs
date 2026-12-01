import test from "node:test";
import assert from "node:assert/strict";

import {
    commonMeasurementUnit,
    getBaseValues,
    measurementUnitRatio,
    parseMeasurementUnit
} from "../utils/measurementUnits.ts";

test("SI byte units use powers of 1000", () => {
    assert.deepEqual(parseMeasurementUnit("MB/s"), {
        label: "MB/s",
        base: "B/s",
        factor: 1_000_000
    });

    assert.deepEqual(parseMeasurementUnit("GB"), {
        label: "GB",
        base: "B",
        factor: 1_000_000_000
    });
});

test("IEC byte units use powers of 1024", () => {
    assert.deepEqual(parseMeasurementUnit("MiB"), {
        label: "MiB",
        base: "B",
        factor: 1_048_576
    });

    assert.deepEqual(parseMeasurementUnit("GiB"), {
        label: "GiB",
        base: "B",
        factor: 1_073_741_824
    });

    assert.notEqual(
        parseMeasurementUnit("GB").factor,
        parseMeasurementUnit("GiB").factor
    );
});

test("bandwidth units retain the per-second base", () => {
    assert.equal(parseMeasurementUnit("GB/s").base, "B/s");

    assert.notEqual(
        parseMeasurementUnit("GB/s").base,
        parseMeasurementUnit("GB").base
    );
});

test("common unit chooses the larger compatible SI prefix", () => {
    const common = commonMeasurementUnit([
        parseMeasurementUnit("MB/s"),
        parseMeasurementUnit("GB/s")
    ]);

    assert.equal(common.label, "GB/s");
    assert.equal(common.factor, 1_000_000_000);
});

test("conversion ratio converts MB/s values to GB/s", () => {
    const ratio = measurementUnitRatio(
        parseMeasurementUnit("MB/s"),
        parseMeasurementUnit("GB/s")
    );

    assert.equal(ratio, 0.001);

    assert.equal(400_000 * ratio, 400);
});

test("rawValues take precedence over display values", () => {
    const trace = {
        unit: "GB",
        values: [1, 2],
        rawValues: [1_000_000_000, 2_000_000_000]
    };

    assert.deepEqual(getBaseValues(trace), [1_000_000_000, 2_000_000_000]);
});

test("IEC values can be reconstructed without rawValues", () => {
    const trace = {
        unit: "GiB",
        values: [1, 2]
    };

    assert.deepEqual(getBaseValues(trace), [1_073_741_824, 2_147_483_648]);
});

test("FLOPS prefixes remain decimal", () => {
    assert.deepEqual(parseMeasurementUnit("GFLOPS"), {
        label: "GFLOPS",
        base: "FLOPS",
        factor: 1_000_000_000
    });
});
