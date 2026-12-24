from dataclasses import dataclass
from enum import Enum
from typing import TypedDict


class MeasurementLevel(str, Enum):
    job = "job"
    node = "node"
    socket = "socket"
    numa = "numa"
    device = "device"
    core = "core"
    thread = "thread"

    def __str__(self) -> str:
        return self.value


class MeasurementGroup(str, Enum):
    cpu = "cpu"
    cache = "cache"
    memory = "memory"
    gpu = "gpu"
    energy = "energy"
    disk = "disk"
    interconnect = "interconnect"

    def __str__(self) -> str:
        return self.value


@dataclass
class Project:
    project_id: str
    name: str


@dataclass
class Configuration:
    config_id: str
    name: str
    shared_projects: list[Project]
    shared_project_ids: list[str]

    def __str__(self) -> str:
        if self.shared_projects:
            names = ", ".join(p.name for p in self.shared_projects)
            return f"{self.name} ({names})"

        return self.name


@dataclass
class BenchmarkRun:
    run_number: int
    name: str
    issuer: str
    config_id: str | None
    config_name: str | None
    state: str
    job_ids: list[int]


@dataclass
class Job:
    job_id: int
    state: str
    run_number: int
    variant: str | None
    node_hashes: set[str]
    node_hashes_complete: bool = True


class BenchmarkVariable(TypedDict):
    key: str
    selected: list[str]
