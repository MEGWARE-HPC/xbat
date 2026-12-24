from collections.abc import Iterable
from typing import Any

from ..client import ApiClient


class NodeService:

    def __init__(self, client: ApiClient) -> None:
        self.client = client

    def get_nodes(
        self,
        node_hashes: Iterable[str] | None = None,
    ) -> dict[str, dict[str, Any]]:

        hashes = (sorted(set(node_hashes))
                  if node_hashes is not None else None)

        if hashes == []:
            return {}

        response = self.client.request(
            "GET",
            "nodes",
            params=({
                "node_hashes": hashes
            } if hashes is not None else None),
        )

        response.raise_for_status()

        return response.json()
