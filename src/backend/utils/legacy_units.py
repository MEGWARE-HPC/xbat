"""
Read-time correction for measurements stored by xbatd versions that scaled
LIKWID byte metrics with binary instead of decimal factors.

LIKWID reports bandwidths in MBytes/s (10^6) and data volumes in GBytes
(10^9). Older xbatd versions multiplied these values by 2^20 and 2^30 before
storing them. The stored rows are left untouched and corrected when queried,
which cannot be applied twice and needs no migration of the database.

Whether a row uses the old scaling is decided per node of a job: xbatd
versions that store canonical values register their node with a
benchmarkVersion, which is also part of the node hash. A node without it (or
without a node document) was measured by an older xbatd.
"""

from backend.utils.node_benchmarks import CANONICAL_BENCHMARK_VERSION

LEGACY_BANDWIDTH_FACTOR = 10**6 / 2**20
LEGACY_VOLUME_FACTOR = 10**9 / 2**30


def legacy_table_factor(table):
    """Correction factor for rows of a table stored with the old scaling."""
    if not table.startswith("likwid_"):
        return None
    if table.endswith("_bw"):
        return LEGACY_BANDWIDTH_FACTOR
    if table.endswith("_vol"):
        return LEGACY_VOLUME_FACTOR
    return None


def get_canonical_nodes(job, node_documents):
    """
    Hostnames of the job that were measured by an xbatd storing canonical units.

    :param job: job document
    :param node_documents: node documents of the hashes used by the job
    :return: set of hostnames
    """
    canonical_hashes = set()
    for node in node_documents or []:
        version = node.get("benchmarkVersion")
        if type(version) is int and version >= CANONICAL_BENCHMARK_VERSION:
            canonical_hashes.add(node.get("hash"))

    nodes = job.get("nodes") or {}
    return {
        hostname
        for hostname, info in nodes.items()
        if isinstance(info, dict) and info.get("hash") in canonical_hashes
    }


def _quote(value):
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def value_expression(table, canonical_nodes):
    """
    SQL expression for the value column of a table including the correction of
    rows stored with the old scaling. Nodes that are not known to store
    canonical units are treated as legacy.
    """
    factor = legacy_table_factor(table)
    if factor is None:
        return "value"

    if not canonical_nodes:
        return f"value * {factor!r}"

    nodes = ", ".join(_quote(node) for node in sorted(canonical_nodes))
    return f"value * if(node IN ({nodes}), 1, {factor!r})"
