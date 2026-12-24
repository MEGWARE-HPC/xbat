from ..client import ApiClient
from ..models import Project


class ProjectService:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    def list_projects(self) -> list[Project]:
        response = self.client.request(
            "GET",
            "projects",
        )

        response.raise_for_status()

        return [
            Project(
                project_id=project["_id"],
                name=project["name"],
            )
            for project in response.json()["data"]
        ]
