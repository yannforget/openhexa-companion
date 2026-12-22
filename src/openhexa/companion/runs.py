"""Runs of the pipelines of a workspace."""

import builtins
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import AliasPath, Field, field_validator, model_validator

from openhexa.companion.pipelines import (
    Pipelines,
    PipelineVersion,
    find_pipeline,
    version_label,
)
from openhexa.companion.transport import (
    ApiModel,
    InvalidInputError,
    NotFoundError,
    Transport,
    check_uuid,
    format_options,
)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    TERMINATING = "terminating"
    SUCCESS = "success"
    FAILED = "failed"
    STOPPED = "stopped"
    SKIPPED = "skipped"

    @property
    def finished(self) -> bool:
        return self in {
            RunStatus.SUCCESS,
            RunStatus.FAILED,
            RunStatus.STOPPED,
            RunStatus.SKIPPED,
        }


RUN_FIELDS = """
  id
  status
  executionDate
  duration
  triggerMode
  progress
  config
  timeout
  user { displayName }
  stoppedBy { displayName }
  version { id name versionNumber }
  pipeline { code workspace { slug } }
"""

LIST_QUERY = f"""
query PipelineRuns($workspace: String!, $code: String!, $page: Int!, $perPage: Int!) {{
  pipelineByCode(workspaceSlug: $workspace, code: $code) {{
    runs(page: $page, perPage: $perPage) {{
      totalPages
      items {{ {RUN_FIELDS} }}
    }}
  }}
}}
"""

GET_QUERY = f"""
query PipelineRun($id: UUID!) {{
  pipelineRun(id: $id) {{
    {RUN_FIELDS}
    logs
    messages {{ message priority timestamp }}
    outputs {{
      __typename
      ... on BucketObject {{ key size }}
      ... on DatabaseTable {{ tableName: name }}
      ... on GenericOutput {{ genericName: name genericType: type uri }}
    }}
    datasetVersions {{ id name dataset {{ slug workspace {{ slug }} }} }}
  }}
}}
"""

RUN_ERRORS = {
    "INVALID_CONFIG": "a parameter value is missing or does not match its type",
    "INVALID_TIMEOUT_VALUE": "the pipeline's timeout is not valid",
    "PERMISSION_DENIED": "the token may not run or stop this pipeline",
    "PIPELINE_ALREADY_COMPLETED": "the run has already finished",
    "PIPELINE_ALREADY_STOPPED": "the run is already stopping or stopped",
    "PIPELINE_DOES_NOT_SUPPORT_PARAMETERS": "this pipeline does not take parameters",
    "PIPELINE_NOT_FOUND": "the pipeline or run does not exist",
    "PIPELINE_RUNS_LIMIT_REACHED": "the organization has reached its limit of runs",
    "PIPELINE_VERSION_NOT_FOUND": "the version does not exist",
}


class RunMessage(ApiModel):
    """A message logged by a pipeline with `current_run.log_*`."""

    priority: str
    message: str
    timestamp: datetime | None = None

    @field_validator("timestamp", mode="before")
    @classmethod
    def _empty_to_none(cls, value: Any) -> Any:
        return value or None


class RunOutput(ApiModel):
    """Something a run produced and declared as an output."""

    type: str
    name: str
    uri: str | None = None
    size: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_graphql_union(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "__typename" not in data:
            return data
        match data["__typename"]:
            case "BucketObject":
                return {"type": "file", "name": data["key"], "size": data["size"]}
            case "DatabaseTable":
                return {"type": "table", "name": data["tableName"]}
            case _:
                return {
                    "type": data["genericType"],
                    "name": data["genericName"] or "",
                    "uri": data["uri"],
                }


class RunDatasetVersion(ApiModel):
    """A dataset version a run published."""

    dataset: str = Field(validation_alias=AliasPath("dataset", "slug"))
    workspace: str = Field(validation_alias=AliasPath("dataset", "workspace", "slug"))
    version: str = Field(validation_alias="name")
    version_id: str = Field(validation_alias="id")


class Run(ApiModel):
    """A run of a pipeline, including logs, messages and outputs when fetched with `get`."""

    id: str
    pipeline: str = Field(validation_alias=AliasPath("pipeline", "code"))
    # Tries RunStatus first: by default Pydantic keeps any string as a plain str.
    status: RunStatus | str = Field(union_mode="left_to_right")
    started_at: datetime | None = Field(default=None, validation_alias="executionDate")
    duration: int = 0
    trigger: str | None = Field(default=None, validation_alias="triggerMode")
    progress: int
    parameters: dict[str, Any] = Field(default_factory=dict, validation_alias="config")
    version: str | None = None
    version_id: str | None = Field(default=None, validation_alias=AliasPath("version", "id"))
    user: str | None = Field(default=None, validation_alias=AliasPath("user", "displayName"))
    timeout: int | None = None
    stopped_by: str | None = Field(
        default=None, validation_alias=AliasPath("stoppedBy", "displayName")
    )
    logs: str = ""
    messages: list[RunMessage] = Field(default_factory=list)
    outputs: list[RunOutput] = Field(default_factory=list)
    dataset_versions: list[RunDatasetVersion] = Field(default_factory=list)

    @field_validator("started_at", mode="before")
    @classmethod
    def _empty_to_none(cls, value: Any) -> Any:
        return value or None

    @field_validator("version", mode="before")
    @classmethod
    def _format_version(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return version_label(value["name"], value["versionNumber"])
        return value

    @property
    def finished(self) -> bool:
        """Whether the run has finished, so its status will no longer change."""
        return isinstance(self.status, RunStatus) and self.status.finished


class Runs:
    """Starts, stops and inspects the runs of the pipelines of a workspace."""

    def __init__(self, transport: Transport, workspace: str, pipelines: Pipelines) -> None:
        self._transport = transport
        self._workspace = workspace
        self._pipelines = pipelines

    def list(self, pipeline: str, *, limit: int | None = 20) -> builtins.list[Run]:
        """List the runs of a pipeline, newest first (without logs/messages/outputs).

        Raises:
            NotFoundError: The workspace has no such pipeline.
        """

        def fetch_page(page: int, per_page: int) -> dict[str, Any]:
            data = find_pipeline(
                self._transport,
                self._workspace,
                LIST_QUERY,
                pipeline,
                page=page,
                perPage=per_page,
            )
            return data["runs"]

        return [Run.model_validate(item) for item in self._transport.paginate(fetch_page, limit)]

    def get(self, run_id: str) -> Run:
        """Get a run with its status, logs, messages, outputs and published dataset versions.

        Raises:
            InvalidInputError: `run_id` is not a UUID.
            NotFoundError: The workspace has no such run.
        """
        check_uuid(run_id, "run ID")
        data = self._transport.query(GET_QUERY, {"id": run_id})["pipelineRun"]
        if data is None or data["pipeline"]["workspace"]["slug"] != self._workspace:
            raise NotFoundError(f"Run '{run_id}' not found in workspace '{self._workspace}'")
        return Run.model_validate(data)

    def start(
        self,
        version: PipelineVersion,
        parameters: dict[str, Any] | None = None,
        *,
        send_notifications: bool = False,
    ) -> Run:
        """Start a run of a pipeline version.

        Raises:
            InvalidInputError: `parameters` includes codes the version does not declare.
            NotFoundError: The workspace has no such pipeline.
            PermissionDeniedError: The token may not run the pipeline.
            APIError: OpenHEXA refused to start the run.
        """
        parameters = parameters or {}
        declared = {parameter.code for parameter in version.parameters}
        unknown = sorted(parameters.keys() - declared)
        if unknown:
            raise InvalidInputError(
                f"Version '{version.label}' of pipeline '{version.pipeline}' has no parameter "
                f"{format_options(unknown)}. Parameters: {format_options(sorted(declared))}"
            )
        pipeline_id = self._pipelines.get(version.pipeline).id
        result = self._transport.mutate(
            "runPipeline",
            {
                "id": pipeline_id,
                "versionId": version.id,
                "config": parameters,
                "sendMailNotifications": send_notifications,
            },
            f"run {{ {RUN_FIELDS} }}",
            action=f"start a run of pipeline '{version.pipeline}' version '{version.label}' "
            f"in workspace '{self._workspace}'",
            reasons=RUN_ERRORS,
        )
        return Run.model_validate(result["run"])

    def stop(self, run_id: str) -> Run:
        """Ask OpenHEXA to stop a run and return its updated state.

        Raises:
            InvalidInputError: `run_id` is not a UUID.
            NotFoundError: The workspace has no such run.
            PermissionDeniedError: The token may not stop the run.
            APIError: The run has already finished or is stopping.
        """
        self.get(run_id)
        self._transport.mutate(
            "stopPipeline",
            {"runId": run_id},
            action=f"stop run '{run_id}' in workspace '{self._workspace}'",
            reasons=RUN_ERRORS,
        )
        return self.get(run_id)
