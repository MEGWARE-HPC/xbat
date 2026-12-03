import type { Job } from "@/repository/modules/jobs";
import type { Benchmark } from "@/repository/modules/benchmarks";
import { getJobState } from "~/utils/misc";

export const useJob = (job: Ref<Job>, benchmark: Ref<Benchmark>) => {
    const rawStates = computed(() => {
        if (job.value?.jobInfo?.jobState) return job.value.jobInfo.jobState;

        if (!benchmark.value?.state) return ["PENDING"];

        if (
            benchmark.value.state == "running" ||
            benchmark.value.state == "pending"
        )
            return [benchmark.value.state.toUpperCase()];

        return [benchmark.value.state];
    });

    const jobState = computed((): { value: string; color: string } => {
        return getJobState(rawStates.value, job.value?.processingFinalized);
    });

    const jobRunning = computed(() => {
        return (
            jobState.value.value === "pending" ||
            jobState.value.value === "running" ||
            (jobState.value.value === "unknown" &&
                ["pending", "running"].includes(benchmark.value?.state))
        );
    });

    const jobId = computed(() => {
        return typeof job.value.jobId === "string"
            ? parseInt(job.value.jobId)
            : job.value.jobId || 0;
    });

    return {
        jobState,
        jobRunning,
        jobId
    };
};

export default useJob;
