from ..client import ApiClient
from ..models import Configuration
from .projects import ProjectService


class ConfigurationService:
    def __init__(
        self,
        client: ApiClient,
        project_service: ProjectService,
    ) -> None:
        self.client = client
        self.project_service = project_service

    def list_configurations(self) -> dict[str, Configuration]:
        response = self.client.request(
            "GET",
            "configurations",
        )

        response.raise_for_status()

        configurations = response.json()["data"]

        projects = {
            project.project_id: project
            for project in self.project_service.list_projects()
        }

        result: dict[str, Configuration] = {}

        for item in configurations:
            config_data = item.get("configuration") or {}

            shared_project_ids = list(config_data.get("sharedProjects") or [])

            shared_projects = [
                projects[project_id]
                for project_id in shared_project_ids
                if project_id in projects
            ]

            config = Configuration(
                config_id=item["_id"],
                name=config_data["configurationName"],
                shared_projects=shared_projects,
                shared_project_ids=shared_project_ids,
            )

            result[config.config_id] = config

        return result
