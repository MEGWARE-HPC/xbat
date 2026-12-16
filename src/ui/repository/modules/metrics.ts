import FetchFactory from "../factory";

export interface Metrics {
    metrics?: JobMetrics;
    nodes?: string[];
    jobId?: number;
    missing?: number[];
}

export interface JobMetrics {
    [key: string]: {
        [key: string]: {
            metrics: {
                [key: string]:
                    | {
                          name: string;
                          description?: string;
                      }
                    | string;
            };
            unit?: string;
            description?: string;
            level_min?: string;
            aggregation?: string;
        };
    };
}

export interface RooflinePoint {
    operational_intensity: number; // FLOPs/byte
    performance: number; // GFLOPS/s of the whole job
    performance_per_node: number; // GFLOPS/s of an average node of the job
}

export type RooflineStatistic = "peak" | "median" | "average" | "total";

export type RooflineStatistics = Record<RooflineStatistic, RooflinePoint>;

export interface RooflineJob {
    sp?: RooflineStatistics;
    dp?: RooflineStatistics;
    nodes?: number;
}

export interface Roofline {
    data: Record<string, RooflineJob>;
    missing?: string[];
}

class MetricModule extends FetchFactory {
    private RESOURCE = "/metrics";

    async get(ids: number[] = [], intersect = false) {
        if (!Array.isArray(ids)) ids = [ids];
        return this.call<Metrics>(
            "GET",
            `${this.RESOURCE}${
                ids.length
                    ? `?jobIds=${ids}${intersect ? "&intersect=true" : ""}`
                    : ""
            }`,
            undefined // body
        );
    }

    async getRoofline(ids: number[]) {
        return this.call<Roofline>(
            "GET",
            `${this.RESOURCE}/roofline?jobIds=${ids}`,
            undefined // body
        );
    }
}

export default MetricModule;
